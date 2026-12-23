"""Settings API: sync (backend, device id, Drive credentials/folder) and the
mpv playback mode.

Tokens (drive_access_token, drive_refresh_token, ...) are written only by
the OAuth flow, never by this endpoint.
"""

from __future__ import annotations

import os
import sqlite3

from fastapi import APIRouter, HTTPException, Request

from app import drive_client
from app.drive_auth import effective_backend
from app.mpv import DEFAULT_MODE, PLAYBACK_MODES
from app.sync import pending_push_count

router = APIRouter(prefix="/settings", tags=["settings"])

# Keys the frontend may set via PUT /settings. Tokens are excluded --
# they are written exclusively by the OAuth flow.
_WHITELIST = {
    "storage_backend",
    "storage_local_root",
    "device_id",
    "drive_client_id",
    "drive_client_secret",
    "drive_root_folder_id",
    "playback_mode",
    # The Play button (v0.3.0 item 1): "top" plays the top source, "list"
    # always opens the source list; if the top source fails, "list" opens
    # the list and "next" tries the next sources (up to 3).
    "play_button",
    "play_fallback",
    # "1"/"": the next episode plays by itself (v0.5.0, app/play_next.py).
    "auto_play_next",
    # Languages (item 4): ISO 639-1 codes from LANGUAGES, and "1"/"" for
    # original-language audio on non-English titles.
    "audio_lang",
    "sub_lang",
    "prefer_original_audio",
    # "1"/"": switch the display to HDR for HDR videos (item 11, app/hdr.py).
    "hdr_auto_switch",
    # "quality"/"low_spec": an HDR video on a screen left in SDR
    # (v0.4.3, app/hdr_lowspec.py).
    "hdr_sdr_mode",
}


PLAY_BUTTON = {"top", "list"}
PLAY_FALLBACK = {"list", "next"}
# The short list offered in Settings > Language (the user asked for a short
# one). mpv matches 2- and 3-letter codes alike.
LANGUAGES = [
    ("en", "English"), ("es", "Spanish"), ("fr", "French"), ("de", "German"),
    ("it", "Italian"), ("pt", "Portuguese"), ("ja", "Japanese"), ("ko", "Korean"),
    ("zh", "Chinese"), ("hi", "Hindi"), ("ru", "Russian"),
]
LANGUAGE_CODES = {code for code, _ in LANGUAGES}
DEFAULTS = {
    "play_button": "top",
    "play_fallback": "list",
    "auto_play_next": "1",
    "audio_lang": "en",
    "sub_lang": "en",
    "prefer_original_audio": "1",
    "hdr_auto_switch": "1",
    "hdr_sdr_mode": "quality",
}
_CHOICES = {
    "play_button": PLAY_BUTTON,
    "play_fallback": PLAY_FALLBACK,
    "auto_play_next": {"1", ""},
    "audio_lang": LANGUAGE_CODES,
    "sub_lang": LANGUAGE_CODES,
    "prefer_original_audio": {"1", ""},
    "hdr_auto_switch": {"1", ""},
    "hdr_sdr_mode": {"quality", "low_spec"},
}


def choice(settings: dict, key: str) -> str:
    """A choice setting's stored value, or its default if unset or unknown."""
    val = settings.get(key)
    return val if val in _CHOICES[key] else DEFAULTS[key]


def language_settings(db_path: str) -> dict:
    """audio_lang, sub_lang and prefer_original_audio (bool), with defaults."""
    stored = {k: _get_setting(db_path, k) for k in ("audio_lang", "sub_lang", "prefer_original_audio")}
    return {
        "audio_lang": choice(stored, "audio_lang"),
        "sub_lang": choice(stored, "sub_lang"),
        "prefer_original_audio": choice(stored, "prefer_original_audio") == "1",
    }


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


def _set_setting(db_path: str, key: str, value: str) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        conn.commit()
    finally:
        conn.close()


def auto_play_next(db_path: str) -> bool:
    return choice({"auto_play_next": _get_setting(db_path, "auto_play_next")},
                  "auto_play_next") == "1"


def playback_mode(db_path: str) -> str:
    """The stored mpv playback mode, or the default if unset or unknown."""
    mode = _get_setting(db_path, "playback_mode")
    return mode if mode in PLAYBACK_MODES else DEFAULT_MODE


def view(db_path: str, pusher=None) -> dict:
    """Return the current settings as a flat dict for the frontend.

    *pusher* (app.state.pusher, when there is one) makes the pending count
    leave out titles it has already pushed."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    # Read sync_status for last_sync fields.
    sync_row = conn.execute("SELECT * FROM sync_status").fetchone()
    conn.close()

    settings = {row["key"]: row["value"] for row in rows}
    access = settings.get("drive_access_token")
    refresh = settings.get("drive_refresh_token")

    last_sync = None
    if sync_row is not None:
        last_sync = {
            "last_sync_at": sync_row["last_sync_at"],
            "last_push_at": sync_row["last_push_at"],
            "pending_count": sync_row["pending_count"],
            "last_error": sync_row["last_error"],
        }

    return {
        # Report the backend actually in use (auto-selected when no explicit
        # setting is present) so the UI shows the truth, not the raw value.
        "storage_backend": effective_backend(settings),
        "storage_local_root": settings.get("storage_local_root"),
        # Effective device id (settings value, else the Windows username,
        # else 'default') so the UI shows what writes are actually stamped.
        "device_id": settings.get("device_id") or os.environ.get("USERNAME", "default"),
        "drive_client_id": settings.get("drive_client_id"),
        # This build has a Google client: no need to ask for one.
        "drive_client_built_in": drive_client.BUILT_IN is not None,
        "drive_root_folder_id": settings.get("drive_root_folder_id"),
        "drive_connected": bool(access and refresh),
        # Set when Google refused the stored sign-in; the panel offers
        # Reconnect. Empty/None when Drive is healthy or not connected.
        "drive_auth_error": settings.get("drive_auth_error") or None,
        "playback_mode": (settings.get("playback_mode")
                          if settings.get("playback_mode") in PLAYBACK_MODES
                          else DEFAULT_MODE),
        "play_button": choice(settings, "play_button"),
        "play_fallback": choice(settings, "play_fallback"),
        "auto_play_next": choice(settings, "auto_play_next") == "1",
        "audio_lang": choice(settings, "audio_lang"),
        "sub_lang": choice(settings, "sub_lang"),
        "prefer_original_audio": choice(settings, "prefer_original_audio") == "1",
        "hdr_auto_switch": choice(settings, "hdr_auto_switch") == "1",
        "hdr_sdr_mode": choice(settings, "hdr_sdr_mode"),
        "languages": [{"code": c, "name": n} for c, n in LANGUAGES],
        "sync": {
            "last_sync": last_sync,
            "pending_count": pending_push_count(db_path, pusher),
        },
    }


def update(db_path: str, updates: dict, pusher=None) -> dict:
    """Apply whitelisted settings; return the refreshed view.

    Raises ValueError for an invalid storage_backend value.
    """
    # Validate storage_backend before writing anything.
    if "storage_backend" in updates:
        val = updates["storage_backend"]
        if val not in ("local", "drive"):
            raise ValueError(f"storage_backend must be 'local' or 'drive'")
    if "playback_mode" in updates and updates["playback_mode"] not in PLAYBACK_MODES:
        raise ValueError(
            "playback_mode must be one of: " + ", ".join(PLAYBACK_MODES))

    for key, allowed in _CHOICES.items():
        if key in updates and updates[key] not in allowed:
            raise ValueError(f"{key} must be one of: " + ", ".join(sorted(a or "''" for a in allowed)))

    for key, value in updates.items():
        if key in _WHITELIST:
            _set_setting(db_path, key, str(value))
    return view(db_path, pusher)


@router.get("")
async def get_settings(request: Request) -> dict:
    return view(_db_path(request), getattr(request.app.state, "pusher", None))


@router.put("")
async def put_settings(request: Request, body: dict) -> dict:
    try:
        return update(_db_path(request), body,
                      getattr(request.app.state, "pusher", None))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
