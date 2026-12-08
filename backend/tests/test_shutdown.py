"""POST /shutdown stops the server gracefully (v0.3.0 item 8).

The shell calls it before exiting, so the lifespan's shutdown runs (save
the playing title, flush Drive pushes, stop mpv) instead of a hard kill.
"""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.main import app


def test_shutdown_sets_should_exit():
    with TestClient(app) as client:
        server = SimpleNamespace(should_exit=False)
        app.state.server = server
        try:
            r = client.post("/shutdown")
            assert r.json() == {"stopping": True}
            assert server.should_exit is True
        finally:
            del app.state.server


def test_shutdown_without_a_server_is_a_no_op():
    with TestClient(app) as client:
        if hasattr(app.state, "server"):
            del app.state.server
        assert client.post("/shutdown").json() == {"stopping": False}


def test_shutdown_refuses_foreign_origins():
    with TestClient(app) as client:
        r = client.post("/shutdown", headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
