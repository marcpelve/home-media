"""Tests for ProgressPusher (P-M3b): debounced per-title cloud push.

Uses a tmp SQLite DB (init_db) + a counting LocalFolderBackend wrapper to
verify debounce, flush, and missing-title no-op behavior.
"""

import asyncio
import sqlite3

from app.db import init_db
from app.storage import LocalFolderBackend
from app.sync import ProgressPusher, push_key_for


class CountingBackend(LocalFolderBackend):
    """LocalFolderBackend that counts write_title calls."""
    def __init__(self, root):
        super().__init__(root)
        self.writes = 0
    def write_title(self, key, data):
        self.writes += 1
        return super().write_title(key, data)


def _add_title(db_path, tmdb_id, type_, title) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            "INSERT INTO titles (tmdb_id, type, title, updated_at) "
            "VALUES (?, ?, ?, datetime('now'))",
            (tmdb_id, type_, title),
        )
        conn.commit()
    finally:
        conn.close()


def test_pusher_debounces(tmp_path):
    """Two schedule calls within the delay produce exactly one write."""
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix")

    be = CountingBackend(tmp_path / "store")

    async def run():
        pusher = ProgressPusher(db, lambda: be, delay_s=0.05)
        pusher.schedule("movie:603")
        await asyncio.sleep(0.02)
        pusher.schedule("movie:603")
        await asyncio.sleep(0.2)

    asyncio.run(run())
    assert be.writes == 1
    assert be.read_title("movie:603") is not None


def test_pusher_flush(tmp_path):
    """flush() pushes all pending keys immediately and returns the count."""
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix")

    be = CountingBackend(tmp_path / "store")

    async def run():
        # Long delay so the timer won't fire before flush().
        pusher = ProgressPusher(db, lambda: be, delay_s=5.0)
        pusher.schedule("movie:603")
        return await pusher.flush()

    pushed = asyncio.run(run())
    assert pushed == 1
    assert be.read_title("movie:603") is not None


def test_pusher_missing_title_noop(tmp_path):
    """Scheduling a key with no local title row produces no write, no crash."""
    db = tmp_path / "d.db"
    init_db(db)
    # No title row for tmdb_id 999.

    be = CountingBackend(tmp_path / "store")

    async def run():
        pusher = ProgressPusher(db, lambda: be, delay_s=0.05)
        pusher.schedule("movie:999")
        await asyncio.sleep(0.2)

    asyncio.run(run())
    assert be.writes == 0


def test_push_key_for(tmp_path):
    """push_key_for returns make_key for an existing title, None otherwise."""
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix")
    _add_title(db, 1396, "tv", "Breaking Bad")

    assert push_key_for(db, 603) == "movie:603"
    assert push_key_for(db, 1396) == "tv:1396"
    assert push_key_for(db, 999) is None


class SlowBackend(CountingBackend):
    """A backend whose writes take a while, like a real Drive push."""
    def write_title(self, key, data):
        import time
        time.sleep(0.5)
        return super().write_title(key, data)


class FailingBackend(CountingBackend):
    def write_title(self, key, data):
        raise RuntimeError("drive said no")


def test_pusher_fire_does_not_block_the_event_loop(tmp_path):
    """While a slow push runs, other coroutines keep running (v0.3.0 item 17).

    _fire used to do the Drive calls on the loop thread, freezing every API
    request until the push finished.
    """
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix")
    be = SlowBackend(tmp_path / "store")

    async def run():
        pusher = ProgressPusher(db, lambda: be, delay_s=0.01)
        pusher.schedule("movie:603")
        ticks = 0
        loop = asyncio.get_running_loop()
        start = loop.time()
        # 0.4 s of 10 ms ticks while the 0.5 s push is in flight.
        while loop.time() - start < 0.4:
            await asyncio.sleep(0.01)
            ticks += 1
        await pusher.flush()  # waits for the in-flight push
        return ticks

    ticks = asyncio.run(run())
    assert ticks >= 20, f"event loop was blocked ({ticks} ticks in 0.4 s)"
    assert be.writes == 1


def test_pusher_logs_a_failed_push(tmp_path, caplog):
    """A failed push is logged, not silently dropped (AGENTS.md: don't
    swallow errors on calls that save data)."""
    import logging
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix")
    be = FailingBackend(tmp_path / "store")

    async def run():
        pusher = ProgressPusher(db, lambda: be, delay_s=0.01)
        pusher.schedule("movie:603")
        await asyncio.sleep(0.2)
        pusher.schedule("movie:603")
        return await pusher.flush()

    with caplog.at_level(logging.WARNING, logger="app.sync"):
        pushed = asyncio.run(run())
    assert pushed == 0
    assert "push movie:603 failed: drive said no" in caplog.text


class FlakyBackend(CountingBackend):
    """Fails while .down is True."""
    down = True

    def write_title(self, key, data):
        if self.down:
            raise RuntimeError("offline")
        return super().write_title(key, data)


def test_flush_retries_a_failed_push(tmp_path):
    """A push that failed earlier is retried by the next flush, so leaving
    the app still pushes everything changed on this PC."""
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix")
    be = FlakyBackend(tmp_path / "store")

    async def run():
        pusher = ProgressPusher(db, lambda: be, delay_s=0.01)
        pusher.schedule("movie:603")
        await asyncio.sleep(0.2)          # timer fires, push fails
        assert pusher.unsynced == {"movie:603"}
        be.down = False
        pushed = await pusher.flush()     # nothing pending, but retried
        return pushed, pusher.unsynced

    pushed, left = asyncio.run(run())
    assert pushed == 1 and left == set()
    assert be.read_title("movie:603") is not None


def test_flush_keeps_keys_while_drive_is_not_connected(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix")
    be = CountingBackend(tmp_path / "store")
    connected = {"on": False}

    async def run():
        pusher = ProgressPusher(
            db, lambda: be if connected["on"] else None, delay_s=5.0)
        pusher.schedule("movie:603")
        first = await pusher.flush()
        left = pusher.unsynced
        connected["on"] = True
        second = await pusher.flush()
        return first, left, second

    first, left, second = asyncio.run(run())
    assert (first, left, second) == (0, {"movie:603"}, 1)


def test_flush_pushes_several_titles(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    for i in (1, 2, 3):
        _add_title(db, i, "movie", f"M{i}")
    be = CountingBackend(tmp_path / "store")

    async def run():
        pusher = ProgressPusher(db, lambda: be, delay_s=5.0)
        for i in (1, 2, 3):
            pusher.schedule(f"movie:{i}")
        return await pusher.flush()

    assert asyncio.run(run()) == 3
    assert be.writes == 3


def test_leave_sync_waits_for_a_running_full_sync(tmp_path):
    """Leaving waits for a full sync that's mid-write, then flushes."""
    import threading
    import time
    from app import sync as sync_mod

    order = []

    class P:
        unsynced: set = set()

        async def flush(self, **kw):
            order.append("flush")
            return 0

    def full_sync():
        with sync_mod._full_sync_lock:
            time.sleep(0.3)
            order.append("full sync done")

    t = threading.Thread(target=full_sync)
    t.start()
    time.sleep(0.05)
    result = asyncio.run(sync_mod.leave_sync(P(), timeout=5.0))
    t.join()
    assert order == ["full sync done", "flush"]
    assert result["pulled"] == 0 and result["error"] is None
    assert not sync_mod._full_sync_lock.locked()


def test_leave_sync_answers_before_the_frontend_gives_up():
    """Review 2026-12-08 §6: a loop sync holding the lock longer than the
    frontend's 15 s quit timeout must not keep leave_sync waiting past it.
    The pusher still flushes."""
    import threading
    import time
    from app import sync as sync_mod

    assert sync_mod.LEAVE_SYNC_WAIT_S < 15

    class P:
        unsynced: set = set()

        async def flush(self, **kw):
            return 2

    release = threading.Event()

    def stuck_full_sync():
        with sync_mod._full_sync_lock:
            release.wait(5)

    t = threading.Thread(target=stuck_full_sync)
    t.start()
    time.sleep(0.05)
    started = time.monotonic()
    result = asyncio.run(sync_mod.leave_sync(P(), timeout=0.3))
    waited = time.monotonic() - started
    release.set()
    t.join()
    assert result["pushed"] == 2
    assert waited < 3, "gave up waiting at the timeout"
    assert not sync_mod._full_sync_lock.locked()
