"""watch.py: two saves of the same title at the same moment."""

import sqlite3
import threading

import pytest

from app import watch
from app.db import init_db


class _PausingConnection(sqlite3.Connection):
    """Waits after looking for the row, so another save can get in between
    the look and the insert (or, with the fix, has to wait for this one)."""

    looked = threading.Event()
    other_done = threading.Event()

    def execute(self, sql, *args):
        cur = super().execute(sql, *args)
        if sql.startswith("SELECT id FROM watch_progress"):
            # Read the answer before the pause, as the code under test does.
            row = cur.fetchone()
            type(self).looked.set()
            type(self).other_done.wait(0.3)
            return _Answer(row)
        return cur


class _Answer:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


@pytest.mark.parametrize("save", [
    lambda db: watch.upsert_progress(db, 79744, 60_000, 2_520_000, season=8, episode=10,
                                     media_type="tv"),
    lambda db: watch.upsert_complete(db, 79744, 8, 10, "tv"),
], ids=["progress", "complete"])
def test_two_saves_at_once_make_one_row(tmp_path, monkeypatch, save):
    """The table has no unique key: both saves found no row and both
    inserted one (reviews 2026-11-28 §1.7 and 2026-12-05 §2.2)."""
    db = str(tmp_path / "watch.db")
    init_db(db)
    _PausingConnection.looked = threading.Event()
    _PausingConnection.other_done = threading.Event()
    real_conn = watch._conn
    errors = []

    def slow_conn(path):
        conn = sqlite3.connect(str(path), factory=_PausingConnection)
        conn.row_factory = sqlite3.Row
        return conn

    def first():
        try:
            save(db)
        except Exception as e:  # reported by the assert below
            errors.append(e)

    monkeypatch.setattr(watch, "_conn", lambda path: (
        slow_conn(path) if threading.current_thread() is t else real_conn(path)))
    t = threading.Thread(target=first)
    t.start()
    assert _PausingConnection.looked.wait(10)
    watch.upsert_progress(db, 79744, 90_000, 2_520_000, season=8, episode=10, media_type="tv")
    _PausingConnection.other_done.set()
    t.join(10)
    assert not errors
    conn = sqlite3.connect(db)
    rows = conn.execute("SELECT season, episode, position_ms FROM watch_progress").fetchall()
    conn.close()
    assert len(rows) == 1, rows
