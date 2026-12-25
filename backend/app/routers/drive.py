"""Drive OAuth routes.

POST /drive/connect    -> start the browser flow (returns the URL to open);
                          also used to reconnect an expired sign-in
GET  /drive/callback   -> code (or error) arrives here from Google
GET  /drive/status     -> connected / needs_reconnect / pending / connect_error
POST /drive/disconnect -> forget the stored sign-in
"""

from __future__ import annotations

import asyncio
import html
import secrets
import sqlite3

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app import drive_client
from app.drive_auth import (
    DRIVE_AUTH_ERROR_KEY,
    DriveAuthError,
    _set_setting,
    complete_connect,
    start_connect,
)

# Why the last browser sign-in attempt failed (cancelled, Google error).
# Cleared when a new attempt starts; read by the Settings panel's poll.
CONNECT_ERROR_KEY = "drive_connect_error"

router = APIRouter(prefix="/drive", tags=["drive"])


def _db_path(request: Request) -> str:
    return request.app.state.db_path


def _get_setting(db_path: str, key: str) -> str | None:
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


@router.post("/connect")
async def connect(request: Request) -> dict:
    db = _db_path(request)
    creds = drive_client.credentials(db)
    if creds is None:
        raise HTTPException(
            status_code=400,
            detail="set drive_client_id and drive_client_secret first",
        )
    _set_setting(db, CONNECT_ERROR_KEY, "")
    result = await asyncio.to_thread(start_connect, db, *creds)
    return result


def _page(title: str, body: str, status_code: int = 200) -> HTMLResponse:
    """Small styled page for the browser tab Google redirects back to."""
    return HTMLResponse(
        status_code=status_code,
        content=(
            "<!doctype html><meta charset='utf-8'><title>Home Media</title>"
            "<body style='font-family:system-ui,sans-serif;background:#141414;"
            "color:#eee;display:grid;place-items:center;height:100vh;margin:0'>"
            f"<div style='text-align:center;max-width:32em'><h1>{title}</h1>"
            f"<p>{body}</p></div></body>"
        ),
    )


def _fail(db: str, message: str) -> HTMLResponse:
    # Record why, and end the pending attempt so the app stops waiting
    # and shows the message instead of spinning until its timeout.
    _set_setting(db, CONNECT_ERROR_KEY, message)
    _set_setting(db, "drive_oauth_state", "")
    return _page(
        "Drive not connected",
        f"{html.escape(message)}<br><br>Go back to Home Media and try again.",
        status_code=400,
    )


def _expired_page() -> HTMLResponse:
    # A stale tab from an older attempt: don't clobber a newer one.
    return _page(
        "Link expired",
        "This sign-in link is from an earlier attempt. Start again "
        "from Home Media &rarr; Settings &rarr; Sync.",
        status_code=400,
    )


@router.get("/callback")
async def callback(request: Request) -> HTMLResponse:
    db = _db_path(request)
    state = request.query_params.get("state", "")
    # Checked before anything it says is believed: an error ends the attempt
    # too. Google sends the state back with an error as well.
    pending = _get_setting(db, "drive_oauth_state")
    if not pending or not secrets.compare_digest(pending.encode(), state.encode()):
        return _expired_page()
    # Cancelling on Google's consent screen comes back as ?error=access_denied
    # with no code; before, that surfaced as a bare "token endpoint 400".
    google_error = request.query_params.get("error", "")
    if google_error:
        if google_error == "access_denied":
            return _fail(db, "Google sign-in was cancelled.")
        return _fail(db, f"Google returned an error: {google_error}.")
    code = request.query_params.get("code", "")
    client_id, client_secret = drive_client.credentials(db) or ("", "")
    try:
        await asyncio.to_thread(
            complete_connect, db, client_id, client_secret, code, state
        )
    except DriveAuthError as e:
        if str(e) == "state mismatch":  # replaced or used in the meantime
            return _expired_page()
        return _fail(db, f"Google sign-in failed ({e}).")
    return _page(
        "Drive connected &check;",
        "Home Media can sync again. You can close this tab.",
    )


@router.get("/status")
async def status(request: Request) -> dict:
    db = _db_path(request)
    access = _get_setting(db, "drive_access_token")
    refresh = _get_setting(db, "drive_refresh_token")
    pending_state = _get_setting(db, "drive_oauth_state")
    raw_expires = _get_setting(db, "drive_access_expires_at")
    expires_at = None
    if raw_expires:
        try:
            expires_at = float(raw_expires)
        except ValueError:
            pass
    auth_error = _get_setting(db, DRIVE_AUTH_ERROR_KEY) or None
    return {
        # Tokens are stored. Not the same as working: see needs_reconnect.
        "connected": bool(access and refresh),
        # Google refused the stored sign-in; only a new sign-in fixes it.
        "needs_reconnect": bool(access and refresh and auth_error),
        "auth_error": auth_error,
        # A browser sign-in is in flight (cleared on success or failure).
        "pending": bool(pending_state),
        "connect_error": _get_setting(db, CONNECT_ERROR_KEY) or None,
        "expires_at": expires_at,
    }


@router.post("/disconnect")
async def disconnect(request: Request) -> dict:
    """Forget the stored Drive sign-in (local only; nothing on Drive changes).

    Keeps the client id/secret and the HomeMedia folder id, so connecting
    again is one click and syncs into the same folder.
    """
    db = _db_path(request)
    for key in (
        "drive_access_token",
        "drive_refresh_token",
        "drive_access_expires_at",
        "drive_oauth_state",
        "drive_oauth_verifier",
        DRIVE_AUTH_ERROR_KEY,
        CONNECT_ERROR_KEY,
    ):
        _set_setting(db, key, "")
    return {"connected": False}
