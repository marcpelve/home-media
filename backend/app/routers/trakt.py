"""Trakt auth + one-time import routes (Device Code Flow).

POST /trakt/auth           -> start a device login, returns user_code + verification_url
GET  /trakt/auth           -> poll the pending flow (pending|authorized|expired|none)
GET  /trakt/status         -> auth state + last import info
POST /trakt/import         -> one-time import of the Trakt watch history (P-M5)

Home's recommendations come from TMDB since v0.4.3 (app.recommendations):
Trakt's only knew the history from before sync moved to Drive.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.sync import import_from_trakt, _get_setting
from app.trakt import TraktAuthError

router = APIRouter(prefix="/trakt", tags=["trakt"])


def _client(request: Request):
    return request.app.state.trakt


def _db_path(request: Request) -> str:
    return request.app.state.db_path


@router.post("/auth")
async def start_auth(request: Request) -> dict:
    client = _client(request)
    try:
        return await client.start_device_login()
    except TraktAuthError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except Exception as e:
        raise HTTPException(
            status_code=502, detail=f"trakt device code request failed: {e}"
        )


@router.get("/auth")
async def poll_auth(request: Request) -> dict:
    client = _client(request)
    try:
        return await client.poll_pending()
    except TraktAuthError as e:
        raise HTTPException(status_code=401, detail=str(e))


@router.get("/status")
async def status(request: Request) -> dict:
    client = _client(request)
    tokens = client.load_tokens()
    username = tokens["username"] if tokens else None
    # Self-heal a placeholder username by fetching the real account.
    if tokens and (not username or username == "unknown"):
        real = await client.get_username()
        if real:
            client.save_tokens(
                real, tokens["access_token"], tokens["refresh_token"],
                tokens["expires_at"],
            )
            username = real
    db_path = _db_path(request)
    last_at = _get_setting(db_path, "trakt_last_import_at")
    last_count_raw = _get_setting(db_path, "trakt_last_import_count")
    last_import = None
    if last_at is not None:
        last_import = {
            "at": last_at,
            "count": int(last_count_raw) if last_count_raw is not None else 0,
        }
    return {
        "authenticated": client.is_authenticated(),
        "username": username,
        "last_import": last_import,
    }


@router.post("/import")
async def trakt_import(request: Request) -> dict:
    client = _client(request)
    if not client.is_authenticated():
        raise HTTPException(status_code=401, detail="not authenticated")
    return await import_from_trakt(client, _db_path(request))
