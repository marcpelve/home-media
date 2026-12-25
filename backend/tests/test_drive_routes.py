"""Drive sign-in routes: status reports a dead sign-in, the browser callback
ends a pending attempt on success AND on failure (so the app stops waiting),
and disconnect forgets the sign-in so the user can start clean.
"""

import sqlite3
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import init_db
from app.drive_auth import DRIVE_AUTH_ERROR_KEY, DRIVE_REAUTH_MESSAGE
from app.routers import drive


def _set(db: str, key: str, value: str) -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
    conn.close()


def _get(db: str, key: str):
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row[0] if row else None


@pytest.fixture
def db(tmp_path) -> str:
    p = tmp_path / "drive_routes.db"
    init_db(p)
    return str(p)


@pytest.fixture
def client(db) -> TestClient:
    # Just the Drive router: no lifespan, no network.
    app = FastAPI()
    app.state.db_path = db
    app.include_router(drive.router)
    return TestClient(app)


def _connected(db: str) -> None:
    _set(db, "drive_client_id", "cid")
    _set(db, "drive_client_secret", "csecret")
    _set(db, "drive_access_token", "at")
    _set(db, "drive_refresh_token", "rt")


def test_status_flags_dead_sign_in(db, client):
    _connected(db)
    assert client.get("/drive/status").json()["needs_reconnect"] is False
    _set(db, DRIVE_AUTH_ERROR_KEY, DRIVE_REAUTH_MESSAGE)
    st = client.get("/drive/status").json()
    assert st["connected"] is True
    assert st["needs_reconnect"] is True
    assert st["auth_error"] == DRIVE_REAUTH_MESSAGE


def test_reconnect_starts_pending_attempt(db, client):
    _connected(db)
    _set(db, DRIVE_AUTH_ERROR_KEY, DRIVE_REAUTH_MESSAGE)
    _set(db, drive.CONNECT_ERROR_KEY, "old failure")
    res = client.post("/drive/connect").json()
    assert "accounts.google.com" in res["authorization_url"]
    st = client.get("/drive/status").json()
    # Old tokens still stored, so "connected" alone can't end the wait;
    # "pending" is what the app polls on.
    assert st["pending"] is True
    assert st["connect_error"] is None


def test_cancelled_sign_in_ends_attempt_with_message(db, client):
    _connected(db)
    url = client.post("/drive/connect").json()["authorization_url"]
    state = parse_qs(urlparse(url).query)["state"][0]
    r = client.get("/drive/callback", params={"error": "access_denied", "state": state})
    assert r.status_code == 400
    assert "cancelled" in r.text
    st = client.get("/drive/status").json()
    assert st["pending"] is False
    assert st["connect_error"] == "Google sign-in was cancelled."


@pytest.mark.parametrize("params", [{}, {"state": ""}, {"state": "not-the-state"}, {"state": "é"}])
def test_an_error_for_another_attempt_changes_nothing(db, client, params):
    _connected(db)
    client.post("/drive/connect")
    r = client.get("/drive/callback", params={"error": "access_denied", **params})
    assert r.status_code == 400 and "earlier attempt" in r.text
    st = client.get("/drive/status").json()
    assert st["pending"] is True and st["connect_error"] is None


def test_an_error_without_an_attempt_changes_nothing(db, client):
    _connected(db)
    r = client.get("/drive/callback", params={"error": "access_denied", "state": ""})
    assert "earlier attempt" in r.text
    assert client.get("/drive/status").json()["connect_error"] is None


def test_stale_callback_does_not_clobber_new_attempt(db, client):
    _connected(db)
    client.post("/drive/connect")
    r = client.get("/drive/callback", params={"code": "c", "state": "not-the-state"})
    assert r.status_code == 400
    assert "earlier attempt" in r.text
    # The real attempt is still pending and has no error recorded.
    st = client.get("/drive/status").json()
    assert st["pending"] is True
    assert st["connect_error"] is None


def test_disconnect_forgets_sign_in_but_keeps_credentials(db, client):
    _connected(db)
    _set(db, "drive_root_folder_id", "folder_1")
    _set(db, DRIVE_AUTH_ERROR_KEY, DRIVE_REAUTH_MESSAGE)
    assert client.post("/drive/disconnect").json() == {"connected": False}
    st = client.get("/drive/status").json()
    assert st["connected"] is False
    assert st["needs_reconnect"] is False
    assert not _get(db, "drive_refresh_token")
    # One-click reconnect into the same folder.
    assert _get(db, "drive_client_id") == "cid"
    assert _get(db, "drive_root_folder_id") == "folder_1"
