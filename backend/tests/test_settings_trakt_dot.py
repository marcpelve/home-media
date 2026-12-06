"""The trakt_dot_dismissed setting: hides the optional Trakt reminder dot.

Trakt is only a one-time history import, so the top-bar reminder can be
dismissed. The choice is stored in the settings table and must survive
restarts; "" brings the reminder back.
"""

from fastapi.testclient import TestClient

from app.db import init_db
from app.main import app


def _client(tmp_path):
    db_path = tmp_path / "test.db"
    init_db(db_path)
    client = TestClient(app)
    client.__enter__()
    app.state.db_path = str(db_path)
    return client, str(db_path)


def test_defaults_to_not_dismissed(tmp_path):
    client, _ = _client(tmp_path)
    try:
        assert client.get("/settings").json()["trakt_dot_dismissed"] is False
    finally:
        client.__exit__(None, None, None)


def test_dismiss_persists_and_can_be_undone(tmp_path):
    client, db = _client(tmp_path)
    try:
        r = client.put("/settings", json={"trakt_dot_dismissed": "1"})
        assert r.status_code == 200
        assert r.json()["trakt_dot_dismissed"] is True
    finally:
        client.__exit__(None, None, None)

    # A fresh app start reads it back from the DB.
    client = TestClient(app)
    with client:
        app.state.db_path = db
        assert client.get("/settings").json()["trakt_dot_dismissed"] is True
        r = client.put("/settings", json={"trakt_dot_dismissed": ""})
        assert r.status_code == 200
        assert r.json()["trakt_dot_dismissed"] is False


def test_invalid_value_is_rejected(tmp_path):
    client, _ = _client(tmp_path)
    try:
        for bad in ("yes", "true", "0", "2"):
            r = client.put("/settings", json={"trakt_dot_dismissed": bad})
            assert r.status_code == 400, bad
        assert client.get("/settings").json()["trakt_dot_dismissed"] is False
    finally:
        client.__exit__(None, None, None)
