"""Tests for pending_push_count: the "pending" number in Settings -> Accounts.

It must count only titles with changes on this PC that Drive doesn't have
yet. Before 2026-12-18 it counted every watch row newer than the last full
sync, so the rows the startup pull brought in from the other PC, and titles
the 30 s pusher had already pushed, showed as pending after a Sync now.
"""

import asyncio
import sqlite3

from app.db import init_db
from app.routers.settings import view
from app.storage import LocalFolderBackend
from app.sync import ProgressPusher, pending_push_count, sync_all_cloud

LAST_PUSH = "2026-12-15 09:30:27"


def _conn(db_path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def _db(tmp_path, last_push=LAST_PUSH):
    """A DB whose device is 'dev-pc', with one movie and one show, and a full
    sync recorded at *last_push*."""
    db = tmp_path / "d.db"
    init_db(db)
    conn = _conn(db)
    try:
        conn.execute("INSERT INTO settings (key, value) VALUES ('device_id', 'dev-pc')")
        for tmdb_id, type_, title in ((603, "movie", "The Matrix"),
                                      (1399, "tv", "Game of Thrones")):
            conn.execute(
                "INSERT INTO titles (tmdb_id, type, title, updated_at) "
                "VALUES (?, ?, ?, '2026-01-01 00:00:00')",
                (tmdb_id, type_, title),
            )
        conn.execute(
            "INSERT INTO sync_status (last_sync_at, last_push_at, pending_count, "
            "last_error) VALUES (?, ?, 0, NULL)",
            (last_push, last_push),
        )
        conn.commit()
    finally:
        conn.close()
    return db


def _watch(db, title_id, type_, updated_at, device, season=None, episode=None):
    conn = _conn(db)
    try:
        conn.execute(
            "INSERT INTO watch_progress (title_id, type, season, episode, "
            "position_ms, device, updated_at) VALUES (?, ?, ?, ?, 1000, ?, ?)",
            (title_id, type_, season, episode, device, updated_at),
        )
        conn.commit()
    finally:
        conn.close()


class FakePusher:
    """The three things pending_push_count reads from ProgressPusher."""
    def __init__(self, pending=(), unsynced=(), pushed_at=None):
        self.pending = set(pending)
        self.unsynced = set(unsynced)
        self.pushed_at = dict(pushed_at or {})


def test_rows_pulled_from_the_other_pc_are_not_pending(tmp_path):
    """The reported case: the startup pull brought in the HTPC's newer rows,
    Sync now pushed nothing, and "pending" still said 9."""
    db = _db(tmp_path)
    for ep in range(1, 10):
        _watch(db, 1399, "tv", f"2026-12-18 2{ep % 4}:00:00", "htpc",
               season=1, episode=ep)
    assert pending_push_count(db) == 0
    assert pending_push_count(db, FakePusher()) == 0


def test_a_change_on_this_pc_is_pending_until_the_pusher_pushes_it(tmp_path):
    db = _db(tmp_path)
    _watch(db, 603, "movie", "2026-12-18 20:00:00", "dev-pc")
    assert pending_push_count(db, FakePusher()) == 1
    # Pushed after the change: no longer pending.
    pushed = FakePusher(pushed_at={"movie:603": "2026-12-18 20:00:31"})
    assert pending_push_count(db, pushed) == 0
    # Changed again after that push: pending again.
    _watch(db, 603, "movie", "2026-12-18 20:05:00", "dev-pc")
    assert pending_push_count(db, pushed) == 1


def test_counts_titles_not_rows_and_each_title_once(tmp_path):
    """Three episodes of one show are one title, also when the pusher's
    queue and the DB both name it; a failed push of another title counts."""
    db = _db(tmp_path)
    for ep in (1, 2, 3):
        _watch(db, 1399, "tv", f"2026-12-18 20:0{ep}:00", "dev-pc",
               season=1, episode=ep)
    pusher = FakePusher(pending={"tv:1399"}, unsynced={"movie:603"})
    assert pending_push_count(db, pusher) == 2


def test_rows_older_than_the_last_full_sync_are_not_pending(tmp_path):
    db = _db(tmp_path)
    _watch(db, 603, "movie", "2026-12-14 10:00:00", "dev-pc")
    assert pending_push_count(db) == 0


def test_doc_form_timestamps_compare_like_sqlite_ones(tmp_path):
    """Pulled rows keep the doc form ('...T...Z'). As a plain string, a
    same-day doc-form time sorts after any SQLite-form one ('T' > ' ')."""
    db = _db(tmp_path, last_push="2026-12-18 21:00:00")
    _watch(db, 603, "movie", "2026-12-18T20:00:00Z", "dev-pc")
    assert pending_push_count(db) == 0
    _watch(db, 1399, "tv", "2026-12-18T22:00:00Z", "dev-pc", season=1, episode=1)
    assert pending_push_count(db) == 1


def test_settings_view_uses_the_pusher(tmp_path):
    db = _db(tmp_path)
    _watch(db, 603, "movie", "2026-12-18 20:00:00", "dev-pc")
    assert view(str(db))["sync"]["pending_count"] == 1
    pushed = FakePusher(pushed_at={"movie:603": "2026-12-18 20:00:31"})
    assert view(str(db), pushed)["sync"]["pending_count"] == 0


def test_the_real_pusher_records_a_successful_push(tmp_path):
    """End to end with ProgressPusher: a row changed on this PC is pending
    while queued and not pending once flush() has pushed it."""
    db = _db(tmp_path)
    conn = _conn(db)
    conn.execute(
        "INSERT INTO watch_progress (title_id, type, position_ms, device) "
        "VALUES (603, 'movie', 1000, 'dev-pc')"  # updated_at = datetime('now')
    )
    conn.commit()
    conn.close()
    be = LocalFolderBackend(tmp_path / "store")

    async def run():
        pusher = ProgressPusher(db, lambda: be, delay_s=60.0)
        pusher.schedule("movie:603")
        await asyncio.sleep(0)  # let the timer be set
        before = pending_push_count(db, pusher)
        await pusher.flush()
        return before, pending_push_count(db, pusher), pusher.pushed_at

    before, after, pushed_at = asyncio.run(run())
    assert before == 1
    assert after == 0
    assert "movie:603" in pushed_at


def test_a_failed_push_stays_pending(tmp_path):
    db = _db(tmp_path)
    _watch(db, 603, "movie", "2026-12-18 20:00:00", "dev-pc")

    class Broken(LocalFolderBackend):
        def write_title(self, key, data):
            raise RuntimeError("drive 500")

    be = Broken(tmp_path / "store")

    async def run():
        pusher = ProgressPusher(db, lambda: be, delay_s=60.0)
        pusher.schedule("movie:603")
        await asyncio.sleep(0)
        await pusher.flush()
        return pending_push_count(db, pusher), pusher.pushed_at

    count, pushed_at = asyncio.run(run())
    assert count == 1
    assert pushed_at == {}


def test_a_title_the_full_sync_couldnt_push_is_pending(tmp_path):
    """Sync now with one failed write showed its error next to "pending: 0"
    (review 2026-11-28 §1.7): the sync's own time counts as the last push."""
    class FlakyBackend(LocalFolderBackend):
        down = True

        def write_title(self, key, data, **kw):
            if self.down and key == "tv:1399":
                raise RuntimeError("Drive API 500")
            return super().write_title(key, data, **kw)

    db = _db(tmp_path)
    _watch(db, 603, "movie", "2026-12-15 10:00:00", "dev-pc")
    _watch(db, 1399, "tv", "2026-12-15 10:00:00", "dev-pc", 1, 1)
    backend = FlakyBackend(tmp_path / "remote")
    result = sync_all_cloud(backend, db)
    assert result["pushed"] == 1 and "tv:1399" in result["error"]
    assert pending_push_count(db) == 1
    backend.down = False
    assert sync_all_cloud(backend, db)["error"] is None
    assert pending_push_count(db) == 0
