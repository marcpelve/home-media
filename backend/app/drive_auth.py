"""Google Drive OAuth (browser flow with local redirect) + token care.

The desktop server is bound to 127.0.0.1:8790, so the OAuth redirect can be
an endpoint of this app. access_type=offline + prompt=consent make Google
issue a refresh token even for an already-authorized account. Tokens live
in the settings table, never in logs.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from app import drive_client, tls
from app.storage import StorageBackend, create_backend

log = logging.getLogger("app.drive_auth")

# Settings key holding a user-facing "reconnect Drive" message after Google
# refuses the refresh token; cleared on the next successful token fetch.
DRIVE_AUTH_ERROR_KEY = "drive_auth_error"
DRIVE_REAUTH_MESSAGE = (
    "Google Drive sign-in expired or was revoked - reconnect Drive in Settings"
)

# drive.file (v0.4.2): only the files this app created - the HomeMedia
# folder and its docs, which is all sync touches. It was the full-Drive
# scope, which Google classes as restricted: published, the app was flagged
# for verification (with a possible paid security assessment). drive.file
# isn't restricted. Grants are per OAuth client, so every PC signed in with
# the same client sees the same folder. A folder made by hand, or by a
# different client, isn't visible: bootstrap then makes a new one and the
# PCs fill it from their own databases (sync never deletes).
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_API_URL = "https://www.googleapis.com/drive/v3"
REDIRECT_URI = "http://127.0.0.1:8790/drive/callback"

# The sync root in My Drive (P-M0): HomeMedia/ with movies/ and shows/.
ROOT_FOLDER_NAME = "HomeMedia"
ROOT_SUBFOLDERS = ("movies", "shows")

# Refresh a touch before expiry so a call can't straddle the boundary.
_REFRESH_SKEW_S = 60.0

# Google's access tokens last an hour. An expiry further away than that was
# stored while this PC's clock ran ahead, and the token may be long dead.
_TOKEN_LIFE_S = 3600.0


class DriveAuthError(Exception):
    """Raised when the OAuth connect or token exchange fails."""


# ---------------------------------------------------------------------------
# Settings helpers (same shape as trakt.py's)
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# OAuth flow
# ---------------------------------------------------------------------------

def start_connect(db_path: str, client_id: str, client_secret: str) -> dict:
    """Begin the browser OAuth flow; return the authorization URL to open."""
    state = secrets.token_urlsafe(16)
    _set_setting(db_path, "drive_oauth_state", state)
    # PKCE: the code Google sends back only works with this verifier, which
    # stays on this PC. The client's secret can't protect it: it ships with
    # the app (drive_client.py).
    verifier = secrets.token_urlsafe(48)
    _set_setting(db_path, "drive_oauth_verifier", verifier)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    params = {
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": DRIVE_SCOPE,
        # WHY offline + consent: even if the user already authorized this
        # client, Google will re-prompt and issue a refresh token.
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    url = f"{AUTH_URL}?{urlencode(params)}"
    return {"authorization_url": url, "redirect_uri": REDIRECT_URI}


def complete_connect(
    db_path: str,
    client_id: str,
    client_secret: str,
    code: str,
    state: str,
    client: httpx.Client | None = None,
) -> dict:
    """Exchange the authorization code for tokens and store them."""
    pending = _get_setting(db_path, "drive_oauth_state")
    # compare_digest prevents timing-side-channel on the state check.
    if not pending or not secrets.compare_digest(pending, state):
        raise DriveAuthError("state mismatch")

    tokens = _token_request(client, {
        "code": code,
        "code_verifier": _get_setting(db_path, "drive_oauth_verifier") or "",
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": REDIRECT_URI,
        "grant_type": "authorization_code",
    })
    _store_tokens(db_path, tokens)
    # Clear the one-time state so a replay of the callback is rejected.
    _set_setting(db_path, "drive_oauth_state", "")
    _set_setting(db_path, "drive_oauth_verifier", "")
    # Bootstrap the sync root folder (idempotent). Without a usable root the
    # connection is useless, so roll the tokens back on failure.
    try:
        bootstrap_drive_root(db_path, tokens["access_token"], client)
    except DriveAuthError:
        _set_setting(db_path, "drive_access_token", "")
        _set_setting(db_path, "drive_refresh_token", "")
        _set_setting(db_path, "drive_access_expires_at", "")
        raise
    return {"connected": True}


# ---------------------------------------------------------------------------
# Drive root folder bootstrap (My Drive/HomeMedia with movies/ + shows/)
# ---------------------------------------------------------------------------

def _drive_headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


def _drive_check(resp: httpx.Response) -> None:
    if resp.status_code >= 400:
        raise DriveAuthError(f"Drive API {resp.status_code}: {resp.text[:200]}")


def _find_folder(
    client: httpx.Client, access_token: str, name: str, parent_id: str
) -> str | None:
    """Id of an untrashed folder named *name* under *parent_id*, or None."""
    q = (
        f"'{parent_id}' in parents and "
        f"mimeType='application/vnd.google-apps.folder' and "
        f"name='{name}' and trashed=false"
    )
    resp = client.get(
        "/files", params={"q": q, "fields": "files(id,name)"},
        headers=_drive_headers(access_token),
    )
    _drive_check(resp)
    files = resp.json().get("files", [])
    return files[0]["id"] if files else None


def _create_folder(
    client: httpx.Client, access_token: str, name: str, parent_id: str | None
) -> str:
    body: dict[str, object] = {
        "name": name,
        "mimeType": "application/vnd.google-apps.folder",
    }
    if parent_id is not None:
        body["parents"] = [parent_id]
    resp = client.post(
        "/files", json=body, headers=_drive_headers(access_token)
    )
    _drive_check(resp)
    return resp.json()["id"]


def bootstrap_drive_root(
    db_path: str, access_token: str, client: httpx.Client | None = None
) -> str:
    """Find or create My Drive/HomeMedia (with movies/ + shows/ subfolders)
    and store its id as ``drive_root_folder_id``. Idempotent: re-running it
    (e.g. after a re-authorize) reuses the existing folders. Raises
    DriveAuthError on API failure; the caller decides the fallout."""
    if client is None:
        with httpx.Client(verify=tls.context(), base_url=DRIVE_API_URL) as c:
            return _bootstrap_root(db_path, access_token, c)
    return _bootstrap_root(db_path, access_token, client)


def _bootstrap_root(
    db_path: str, access_token: str, client: httpx.Client
) -> str:
    root_id = _find_folder(client, access_token, ROOT_FOLDER_NAME, "root")
    known = _get_setting(db_path, "drive_root_folder_id")
    if root_id is None:
        root_id = _create_folder(client, access_token, ROOT_FOLDER_NAME, None)
        if known:
            # The folder used before isn't visible to this sign-in (made by
            # another OAuth client, or by hand, under drive.file). The new
            # one fills from this PC's database on the next sync.
            log.warning("drive: the %s folder used before (%s) isn't visible to "
                        "this sign-in; created a new one (%s)",
                        ROOT_FOLDER_NAME, known, root_id)
        else:
            log.info("drive: created the %s folder (%s)", ROOT_FOLDER_NAME, root_id)
    else:
        log.info("drive: using the %s folder (%s)%s", ROOT_FOLDER_NAME, root_id,
                 "" if not known or known == root_id else f", not {known} as before")
    for name in ROOT_SUBFOLDERS:
        if _find_folder(client, access_token, name, root_id) is None:
            _create_folder(client, access_token, name, root_id)
    _set_setting(db_path, "drive_root_folder_id", root_id)
    return root_id


def _token_request(client: httpx.Client | None, form: dict) -> dict:
    """POST the token endpoint; return the JSON response.

    *client* is injectable for tests (httpx.MockTransport).
    """
    if client is None:
        with httpx.Client(verify=tls.context()) as c:
            resp = c.post(TOKEN_URL, data=form)
    else:
        resp = client.post(TOKEN_URL, data=form)
    if resp.status_code != 200:
        raise DriveAuthError(f"token endpoint {resp.status_code}")
    return resp.json()


def _store_tokens(db_path: str, tokens: dict) -> None:
    """Persist OAuth token response into the settings table."""
    _set_setting(db_path, "drive_access_token", tokens["access_token"])
    # Google rotates the refresh token; a response without one keeps the
    # existing stored refresh token.
    if "refresh_token" in tokens:
        _set_setting(db_path, "drive_refresh_token", tokens["refresh_token"])
    expires_in = min(tokens.get("expires_in", _TOKEN_LIFE_S), _TOKEN_LIFE_S)
    _set_setting(
        db_path, "drive_access_expires_at", str(time.time() + expires_in)
    )
    # Fresh tokens (first connect, reconnect or refresh) mean the sign-in
    # works again: drop any "reconnect Drive" message.
    _set_setting(db_path, DRIVE_AUTH_ERROR_KEY, "")


# ---------------------------------------------------------------------------
# Token care (refresh on expiry)
# ---------------------------------------------------------------------------

def get_valid_access_token(
    db_path: str, client: httpx.Client | None = None
) -> str | None:
    """Return a usable access token, refreshing if within 60s of expiry.

    Returns None when Drive is not connected (no tokens stored).
    """
    access = _get_setting(db_path, "drive_access_token")
    if not access:
        return None

    raw = _get_setting(db_path, "drive_access_expires_at")
    try:
        expires_at = float(raw) if raw else 0.0
    except ValueError:
        expires_at = 0.0

    # Token still valid (not within the skew window).
    if _REFRESH_SKEW_S < expires_at - time.time() < _TOKEN_LIFE_S + _REFRESH_SKEW_S:
        return access

    # Need a refresh: requires a stored refresh token + client credentials.
    refresh = _get_setting(db_path, "drive_refresh_token")
    creds = drive_client.credentials(db_path)
    if not (refresh and creds):
        return None
    client_id, client_secret = creds

    tokens = _token_request(client, {
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    })
    _store_tokens(db_path, tokens)
    return tokens["access_token"]


# ---------------------------------------------------------------------------
# Backend factory (valid token per use)
# ---------------------------------------------------------------------------

def effective_backend(settings: dict) -> str:
    """Explicit storage_backend wins; else 'drive' when Drive tokens are
    present, else 'local'."""
    explicit = settings.get("storage_backend")
    if explicit in ("local", "drive"):
        return explicit
    connected = bool(
        settings.get("drive_access_token")
        and settings.get("drive_refresh_token")
    )
    return "drive" if connected else "local"


def make_cloud_backend(
    db_path: str, client: httpx.Client | None = None,
    timeout: httpx.Timeout | None = None,
) -> StorageBackend | None:
    """Build a StorageBackend with a VALID access token.

    WHY per-use: a cached access token expires after ~1h, so every sync
    operation goes through this factory to get a fresh (or refreshed) token.
    Returns None when Drive is not connected or configuration is incomplete.
    The local folder is only for tests, development and the rollback in PLAN
    S16: it's used when a setting asks for it. Without one, a PC that isn't
    connected (or after Disconnect) used to sync to data/storage in the
    working directory: inside the program folder, for the installed app.
    *timeout* goes to create_backend (a short one while the app closes).
    """
    settings: dict = {}
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    conn.close()
    settings = {row["key"]: row["value"] for row in rows}

    # Auto-select the backend (explicit setting is the rollback lever;
    # otherwise connection state decides) so an unconfigured peer syncs
    # once Drive is connected.
    eff = dict(settings)
    eff["storage_backend"] = effective_backend(settings)

    if eff["storage_backend"] == "drive":
        try:
            token = get_valid_access_token(db_path, client)
        except DriveAuthError as e:
            # Google refused the refresh token: revoked, or expired (an OAuth
            # app left in "Testing" publishing status gets refresh tokens
            # that die after 7 days). Only reconnecting fixes it. This used
            # to propagate out of the startup lifespan and kill the whole
            # backend - cloud sync is optional, the app must still start.
            log.warning("%s (%s)", DRIVE_REAUTH_MESSAGE, e)
            _set_setting(db_path, DRIVE_AUTH_ERROR_KEY, DRIVE_REAUTH_MESSAGE)
            return None
        except httpx.HTTPError as e:
            # Offline or Google unreachable: transient. Sync resumes on a
            # later tick; nothing to tell the user.
            log.warning("Drive token refresh failed (network): %s", e)
            return None
        if token is None:
            return None
        if settings.get(DRIVE_AUTH_ERROR_KEY):
            _set_setting(db_path, DRIVE_AUTH_ERROR_KEY, "")
        eff["drive_access_token"] = token
        # Lazy bootstrap: connections made before the root folder existed
        # (or a wiped setting) get HomeMedia/ created on demand, so a
        # re-authorize is never required.
        if not eff.get("drive_root_folder_id"):
            try:
                bootstrap_drive_root(db_path, token, client)
            except DriveAuthError:
                return None
            eff["drive_root_folder_id"] = _get_setting(
                db_path, "drive_root_folder_id"
            )
    elif not settings.get("storage_local_root"):
        if settings.get("storage_backend") != "local":
            return None
        # Next to the database: data/storage in a checkout.
        eff["storage_local_root"] = str(Path(db_path).parent / "storage")

    try:
        return create_backend(eff, timeout)
    except (ValueError, KeyError):
        return None
