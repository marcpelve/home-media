"""The Drive pull at launch runs in the background (v0.3.1 startup work).

It used to run inside the lifespan: the Drive sign-in refresh plus reading
every remote doc held up the first request by ~5 s on the dev PC. Now the
backend answers at once, GET /sync/startup reports the pull, and it holds
the full-sync lock so "Sync now" can't pull the same docs alongside it.
"""

import logging
import threading
import time

from fastapi.testclient import TestClient

import app.main as main_mod
from app import sync as sync_mod
from app.main import app


def _wait_done(client, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = client.get("/sync/startup").json()
        if st["done"]:
            return st
        time.sleep(0.05)
    raise AssertionError("startup pull never finished")


def test_backend_answers_before_a_slow_drive(monkeypatch):
    gate = threading.Event()

    def slow_backend(db):
        gate.wait(5)  # Drive sign-in taking its time
        return None
    monkeypatch.setattr(main_mod, "make_cloud_backend", slow_backend)
    # No timing assertion (Windows CI boxes vary): /health answering while
    # the sign-in is still blocked is the proof.
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/sync/startup").json()["done"] is False
        gate.set()
        st = _wait_done(client)
    assert st["connected"] is False


def test_pull_result_is_reported(monkeypatch, caplog):
    monkeypatch.setattr(main_mod, "make_cloud_backend", lambda db: object())
    monkeypatch.setattr(main_mod, "startup_pull", lambda b, db: (3, []))
    with caplog.at_level(logging.INFO, logger="app.main"):
        with TestClient(app) as client:
            st = _wait_done(client)
    assert (st["connected"], st["changed"], st["error"]) == (True, 3, None)
    assert "startup pull: 3 rows changed, 0 errors" in caplog.text


def test_a_failing_drive_never_breaks_startup(monkeypatch):
    def boom(db):
        raise RuntimeError("invalid_grant")
    monkeypatch.setattr(main_mod, "make_cloud_backend", boom)
    with TestClient(app) as client:
        st = _wait_done(client)
        assert client.get("/health").status_code == 200
    assert st["done"] is True and "invalid_grant" in st["error"]


def test_startup_pull_holds_the_full_sync_lock(monkeypatch):
    seen = {}

    def fake_pull(backend, db):
        seen["busy"] = sync_mod.run_full_sync(object(), db, False)
        return 1, [], {}
    monkeypatch.setattr(sync_mod, "pull", fake_pull)
    changed, errors = sync_mod.startup_pull(object(), "x.db")
    assert (changed, errors) == (1, [])
    assert seen["busy"]["error"] == sync_mod.BUSY
    assert not sync_mod._full_sync_lock.locked()


def test_startup_timing_is_logged(monkeypatch, caplog):
    monkeypatch.setattr(main_mod, "make_cloud_backend", lambda db: None)
    with caplog.at_level(logging.INFO, logger="app.main"):
        with TestClient(app) as client:
            r = client.post("/startup-timing", json={"backend_ms": 640, "home_ms": 1210})
            bad = client.post("/startup-timing", json={"backend_ms": "soon"})
    assert r.status_code == 200 and bad.status_code == 400
    assert "startup: backend answered after 640 ms, Home drawn after 1210 ms" in caplog.text
