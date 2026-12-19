"""Cloud sync routes: manual sync + status.

POST /sync          -> pull cloud docs, push the local titles that are newer
                       (?reason=quit|close: leaving the app; pushes only what
                       changed on this PC, no pull; logged)
GET  /sync/status   -> storage backend + pending count + last sync result
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3

from fastapi import APIRouter, Request

from app.drive_auth import DRIVE_AUTH_ERROR_KEY, effective_backend, make_cloud_backend
from app.sync import (BUSY, leave_sync, pending_push_count, read_counts,
                      run_full_sync)

router = APIRouter(prefix="/sync", tags=["sync"])
log = logging.getLogger("app.sync")


def _db_path(request: Request) -> str:
    return request.app.state.db_path


def _settings(request: Request) -> dict:
    """The settings table as a {key: value} dict (drives backend selection)."""
    conn = sqlite3.connect(_db_path(request))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    conn.close()
    return {row["key"]: row["value"] for row in rows}


@router.get("/startup")
def startup_status(request: Request) -> dict:
    """The background pull at launch (main._startup_sync): done, whether
    Drive is connected, rows changed and any error. The frontend polls it
    once after launch to refresh Home when the pull brought changes."""
    st = getattr(request.app.state, "startup_sync", None)
    if st is None:
        return {"done": True, "connected": False, "changed": 0, "error": None}
    return dict(st)


@router.post("")
async def sync(request: Request, reason: str | None = None) -> dict:
    # Only known reasons reach the log: the value comes from a query string.
    # "quit" is the power button, "close" the window's X (v0.3.0 item 8).
    label = reason if reason in ("quit", "close") else "manual"
    if label != "manual":
        # Leaving the app pushes only what changed on this PC (see
        # leave_sync): a full sync read every title from Drive first and made
        # closing take several seconds.
        result = await leave_sync(getattr(request.app.state, "pusher", None))
        (log.warning if result.get("error") else log.info)(
            "sync (%s): pushed=%s changed here, error=%s, %.1fs",
            label, result["pushed"], result["error"], result["seconds"],
        )
        return result
    # make_cloud_backend returns None when Drive is unconnected or config
    # is incomplete; report "not configured" instead of erroring the route.
    backend = await asyncio.to_thread(make_cloud_backend, _db_path(request))
    if backend is None:
        reason_text = _settings(request).get(DRIVE_AUTH_ERROR_KEY) or "sync not configured"
        log.info("sync (%s) skipped: %s", label, reason_text)
        return {"pushed": 0, "pulled": 0, "error": reason_text}
    # to_thread: blocking sqlite (and, later, blocking Drive calls) off the
    # event loop.
    result = await asyncio.to_thread(run_full_sync, backend, _db_path(request), False)
    if result.get("error") == BUSY:
        log.info("sync (%s) skipped: %s", label, BUSY)
        return result
    # Logged so a quit sync can be checked afterwards: the access log is
    # off, and the app is gone by the time anyone looks.
    (log.warning if result.get("error") else log.info)(
        "sync (%s): pushed=%s pulled=%s error=%s%s",
        label, result.get("pushed"), result.get("pulled"), result.get("error"),
        read_counts(result),
    )
    return result


@router.get("/status")
def status(request: Request) -> dict:
    settings = _settings(request)
    conn = sqlite3.connect(_db_path(request))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM sync_status").fetchone()
    conn.close()
    return {
        # Effective backend (auto-selected when no explicit setting), so the
        # status reflects what is actually in use.
        "storage_backend": effective_backend(settings),
        "pending_count": pending_push_count(
            _db_path(request), getattr(request.app.state, "pusher", None)),
        "last_sync": (
            {
                "last_sync_at": row["last_sync_at"],
                "last_push_at": row["last_push_at"],
                "pending_count": row["pending_count"],
                "last_error": row["last_error"],
            }
            if row
            else None
        ),
    }
