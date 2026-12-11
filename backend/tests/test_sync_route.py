"""POST /sync logs its result: the power button runs a sync just before the
app quits, and backend.log is the only place to check afterwards that it
ran (the access log is off). Only known reasons ("quit", "close") reach the
log. Leaving the app pushes only what changed here; Sync now is a full sync.
"""

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import init_db
from app.routers import sync as sync_router


@pytest.fixture
def db(tmp_path) -> str:
    p = tmp_path / "sync_route.db"
    init_db(p)
    return str(p)


@pytest.fixture
def client(db) -> TestClient:
    # Just the sync router: no lifespan, no network.
    app = FastAPI()
    app.state.db_path = db
    app.include_router(sync_router.router)
    return TestClient(app)


def _fake_cloud(monkeypatch, result):
    monkeypatch.setattr(sync_router, "make_cloud_backend", lambda db: object())
    monkeypatch.setattr(sync_router, "run_full_sync", lambda backend, db, wait: result)


class _FakePusher:
    def __init__(self, pushed=0, left=()):
        self._pushed = pushed
        self.unsynced = set(left)
        self.flushed = 0

    async def flush(self, **kw):
        self.flushed += 1
        return self._pushed


def _no_full_sync(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("leaving the app must not run a full sync")
    monkeypatch.setattr(sync_router, "make_cloud_backend", boom)
    monkeypatch.setattr(sync_router, "run_full_sync", boom)


def test_quit_pushes_only_what_changed_and_is_logged(client, monkeypatch, caplog):
    _no_full_sync(monkeypatch)
    pusher = _FakePusher(pushed=2)
    client.app.state.pusher = pusher
    with caplog.at_level(logging.INFO, logger="app.sync"):
        r = client.post("/sync?reason=quit")
    body = r.json()
    assert (body["pushed"], body["pulled"], body["error"]) == (2, 0, None)
    assert pusher.flushed == 1
    assert "sync (quit): pushed=2 changed here, error=None" in caplog.text


def test_failed_sync_logs_a_warning(client, monkeypatch, caplog):
    _fake_cloud(monkeypatch, {"pushed": 0, "pulled": 0, "error": "pull: boom"})
    with caplog.at_level(logging.INFO, logger="app.sync"):
        client.post("/sync")
    rec = [r for r in caplog.records if r.name == "app.sync"][-1]
    assert rec.levelno == logging.WARNING
    assert "sync (manual): pushed=0 pulled=0 error=pull: boom" in rec.getMessage()


def test_unconfigured_sync_is_logged_as_skipped(client, monkeypatch, caplog):
    monkeypatch.setattr(sync_router, "make_cloud_backend", lambda db: None)
    with caplog.at_level(logging.INFO, logger="app.sync"):
        r = client.post("/sync")
    assert r.json()["error"] == "sync not configured"
    assert "sync (manual) skipped: sync not configured" in caplog.text


def test_leaving_with_unpushed_titles_logs_a_warning(client, monkeypatch, caplog):
    _no_full_sync(monkeypatch)
    client.app.state.pusher = _FakePusher(pushed=0, left={"tv:1"})
    with caplog.at_level(logging.INFO, logger="app.sync"):
        r = client.post("/sync?reason=quit")
    assert r.json()["error"] == "1 title(s) not pushed"
    rec = [r for r in caplog.records if r.name == "app.sync"][-1]
    assert rec.levelno == logging.WARNING


def test_unknown_reason_is_not_logged_verbatim(client, monkeypatch, caplog):
    _fake_cloud(monkeypatch, {"pushed": 0, "pulled": 0, "error": None})
    with caplog.at_level(logging.INFO, logger="app.sync"):
        client.post("/sync", params={"reason": "evil\nFAKE LINE"})
    assert "FAKE LINE" not in caplog.text
    assert "sync (manual)" in caplog.text


def test_close_sync_is_logged(client, monkeypatch, caplog):
    _no_full_sync(monkeypatch)
    client.app.state.pusher = _FakePusher(pushed=1)
    with caplog.at_level(logging.INFO, logger="app.sync"):
        client.post("/sync?reason=close")
    assert "sync (close): pushed=1 changed here, error=None" in caplog.text


def test_leaving_without_a_pusher_is_a_no_op(client, monkeypatch):
    _no_full_sync(monkeypatch)
    r = client.post("/sync?reason=close")
    assert r.json()["pushed"] == 0 and r.json()["error"] is None


def test_sync_now_does_not_wait_and_reports_busy(client, monkeypatch, caplog):
    from app.sync import BUSY
    seen = {}

    def fake(backend, db, wait):
        seen["wait"] = wait
        return {"pushed": 0, "pulled": 0, "error": BUSY}

    monkeypatch.setattr(sync_router, "make_cloud_backend", lambda db: object())
    monkeypatch.setattr(sync_router, "run_full_sync", fake)
    with caplog.at_level(logging.INFO, logger="app.sync"):
        r = client.post("/sync")
    assert r.json()["error"] == "already syncing"
    assert seen["wait"] is False
    assert "sync (manual) skipped: already syncing" in caplog.text
