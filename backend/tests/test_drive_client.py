"""Drive sign-in with the Google client built into the app (v0.4.5)."""

import base64
import hashlib
import json
import sqlite3
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app import drive_auth, drive_client
from app.routers import settings as settings_router
from tests.test_drive_auth import _get, _make_oauth_drive_handler, _oauth_drive_client, _set
from tests.test_drive_routes import client, db  # noqa: F401 (fixtures)

BUILT_IN = ("built-in-id", "built-in-secret")


def _params(url: str) -> dict:
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


@pytest.mark.parametrize("content,want", [
    (json.dumps({"client_id": "a", "client_secret": "b"}), ("a", "b")),
    (json.dumps({"client_id": "a"}), None),
    (json.dumps({"client_id": "", "client_secret": "b"}), None),
    ("[]", None), ("{", None), (None, None),
])
def test_reading_the_file(tmp_path, content, want):
    if content is not None:
        (tmp_path / "drive-client.json").write_text(content, encoding="utf-8")
    assert drive_client.read(tmp_path) == want


def test_a_saved_client_wins_and_half_a_one_doesnt_count(db, monkeypatch):  # noqa: F811
    assert drive_client.credentials(db) is None  # run from source: none
    monkeypatch.setattr(drive_client, "BUILT_IN", BUILT_IN)
    assert drive_client.credentials(db) == BUILT_IN
    _set(db, "drive_client_id", "own-id")
    assert drive_client.credentials(db) == BUILT_IN
    _set(db, "drive_client_secret", "own-secret")
    assert drive_client.credentials(db) == ("own-id", "own-secret")


def test_a_fresh_install_connects_without_typing_anything(db, client, monkeypatch):  # noqa: F811
    assert client.post("/drive/connect").status_code == 400
    monkeypatch.setattr(drive_client, "BUILT_IN", BUILT_IN)
    url = client.post("/drive/connect").json()["authorization_url"]
    params = _params(url)
    assert params["client_id"] == "built-in-id"
    assert "built-in-secret" not in url

    # Google sends the code back to /drive/callback.
    sent = []
    real = drive_auth._token_request

    def token_request(_client, form):
        sent.append(form)
        return real(_oauth_drive_client(_make_oauth_drive_handler()), form)

    monkeypatch.setattr(drive_auth, "_token_request", token_request)
    monkeypatch.setattr(drive_auth, "bootstrap_drive_root", lambda *a, **k: "root")
    r = client.get("/drive/callback", params={"code": "c", "state": params["state"]})
    assert r.status_code == 200 and "connected" in r.text
    assert (sent[0]["client_id"], sent[0]["client_secret"]) == BUILT_IN
    # PKCE: the verifier matches the challenge in the link, and is used once.
    digest = hashlib.sha256(sent[0]["code_verifier"].encode()).digest()
    assert params["code_challenge"] == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert params["code_challenge_method"] == "S256"
    assert _get(db, "drive_oauth_verifier") == ""
    # Nothing about the client is stored on the PC.
    conn = sqlite3.connect(db)
    values = {v for (v,) in conn.execute("SELECT value FROM settings")}
    conn.close()
    assert not values & set(BUILT_IN)


def test_an_expired_token_is_refreshed_with_the_built_in_client(db, monkeypatch):  # noqa: F811
    _set(db, "drive_access_token", "old")
    _set(db, "drive_refresh_token", "rt")
    _set(db, "drive_access_expires_at", "1")
    assert drive_auth.get_valid_access_token(db) is None
    monkeypatch.setattr(drive_client, "BUILT_IN", BUILT_IN)
    forms = []

    def handler(request):
        forms.append(_params("?" + request.content.decode()))
        return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        assert drive_auth.get_valid_access_token(db, c) == "new"
    assert (forms[0]["client_id"], forms[0]["client_secret"]) == BUILT_IN


def test_settings_says_only_whether_there_is_one(db, monkeypatch):  # noqa: F811
    assert settings_router.view(db)["drive_client_built_in"] is False
    monkeypatch.setattr(drive_client, "BUILT_IN", BUILT_IN)
    view = settings_router.view(db)
    assert view["drive_client_built_in"] is True and view["drive_client_id"] is None
    assert "built-in" not in json.dumps(view)
