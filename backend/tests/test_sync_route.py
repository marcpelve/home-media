"""POST /sync logs its result: the power button runs a sync just before the
app quits, and backend.log is the only place to check afterwards that it
ran (the access log is off). Only known reasons ("quit") reach the log.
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


def test_quit_sync_is_logged(client, monkeypatch, caplog):
    _fake_cloud(monkeypatch, {"pushed": 2, "pulled": 1, "error": None})
    with caplog.at_level(logging.INFO, logger="app.sync"):
        r = client.post("/sync?reason=quit")
    assert r.json() == {"pushed": 2, "pulled": 1, "error": None}
    assert "sync (quit): pushed=2 pulled=1 error=None" in caplog.text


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
        r = client.post("/sync?reason=quit")
    assert r.json()["error"] == "sync not configured"
    assert "sync (quit) skipped: sync not configured" in caplog.text


def test_unknown_reason_is_not_logged_verbatim(client, monkeypatch, caplog):
    _fake_cloud(monkeypatch, {"pushed": 0, "pulled": 0, "error": None})
    with caplog.at_level(logging.INFO, logger="app.sync"):
        client.post("/sync", params={"reason": "evil\nFAKE LINE"})
    assert "FAKE LINE" not in caplog.text
    assert "sync (manual)" in caplog.text


def test_close_sync_is_logged_and_waits(client, monkeypatch, caplog):
    seen = {}

    def fake(backend, db, wait):
        seen["wait"] = wait
        return {"pushed": 1, "pulled": 0, "error": None}

    monkeypatch.setattr(sync_router, "make_cloud_backend", lambda db: object())
    monkeypatch.setattr(sync_router, "run_full_sync", fake)
    with caplog.at_level(logging.INFO, logger="app.sync"):
        client.post("/sync?reason=close")
    assert "sync (close): pushed=1 pulled=0 error=None" in caplog.text
    assert seen["wait"] is True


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
