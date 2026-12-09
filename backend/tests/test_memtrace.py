"""Opt-in memory tracing (review 2026-12-08 §4): off unless HM_TRACEMALLOC
is set, and its report names the lines holding and gaining memory."""

import tracemalloc

from fastapi.testclient import TestClient

import app.main as main_mod
from app import memtrace
from app.main import app


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("HM_TRACEMALLOC", raising=False)
    monkeypatch.setattr(main_mod, "make_cloud_backend", lambda db: None)
    was = tracemalloc.is_tracing()
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert tracemalloc.is_tracing() == was


def test_switch_values(monkeypatch):
    for v, on in [("1", True), ("true", True), ("ON", True), ("0", False), ("", False)]:
        monkeypatch.setenv("HM_TRACEMALLOC", v)
        assert memtrace.enabled() is on
    monkeypatch.setenv("HM_TRACEMALLOC_MINUTES", "2")
    assert memtrace.interval_s() == 120
    monkeypatch.setenv("HM_TRACEMALLOC_MINUTES", "soon")
    assert memtrace.interval_s() == 600


def test_report_shows_top_lines_and_growth():
    started = not tracemalloc.is_tracing()
    if started:
        tracemalloc.start(1)
    try:
        base = memtrace._snapshot()
        hoard = [bytearray(1024) for _ in range(2000)]  # ~2 MB on this line
        text = memtrace.report(memtrace._snapshot(), base)
        assert "memtrace: Python heap" in text
        assert "most growth since the first report" in text
        growth = text.split("most growth")[1]
        assert "test_memtrace.py" in growth.splitlines()[1]
        del hoard
    finally:
        if started:
            tracemalloc.stop()
