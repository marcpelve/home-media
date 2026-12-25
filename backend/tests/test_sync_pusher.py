"""Tests for ProgressPusher (P-M3b): debounced per-title cloud push.

Uses a tmp SQLite DB (init_db) + a counting LocalFolderBackend wrapper to
verify debounce, flush, and missing-title no-op behavior.
"""

import asyncio
import threading
import time
import sqlite3

import pytest

from app.db import init_db
from app.storage import LocalFolderBackend
from app.sync import ProgressPusher, pending_push_count, push_key_for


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


async def _pushed(pusher) -> None:
    """Until every timer has fired and its push is over."""
    async with asyncio.timeout(10):
        while pusher._pending or pusher._timers or pusher._inflight:
            await asyncio.sleep(0.005)


def test_pusher_debounces(tmp_path):
    """Two schedule calls within the delay produce exactly one write."""
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix")

    be = CountingBackend(tmp_path / "store")

    async def run():
        pusher = ProgressPusher(db, lambda: be, delay_s=0.2)
        pusher.schedule("movie:603")
        await asyncio.sleep(0)  # its timer is set
        first = pusher._timers["movie:603"]
        pusher.schedule("movie:603")
        pusher.schedule("movie:603")  # both before the loop runs
        await asyncio.sleep(0)
        assert first.cancelled() and len(pusher._timers) == 1
        await _pushed(pusher)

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
        pusher = ProgressPusher(db, lambda: be, delay_s=0.01)
        pusher.schedule("movie:999")
        await _pushed(pusher)

    asyncio.run(run())
    assert be.writes == 0


def test_pusher_without_a_drive_connection_keeps_the_key(tmp_path):
    """The factory returns None: nothing is written, nothing is lost."""
    db = tmp_path / "d.db"
    init_db(db)

    async def run():
        pusher = ProgressPusher(db, lambda: None, delay_s=0.01)
        pusher.schedule("movie:603")
        await _pushed(pusher)
        return pusher.unsynced

    assert asyncio.run(run()) == {"movie:603"}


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
    """A write that takes until the event loop says it's done."""
    def __init__(self, root):
        super().__init__(root)
        self.started, self.release = threading.Event(), threading.Event()

    def write_title(self, key, data):
        self.started.set()
        self.loop_ran = self.release.wait(5)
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
        while not be.started.is_set():
            await asyncio.sleep(0.005)
        be.release.set()  # only gets here while the push runs elsewhere
        await pusher.flush()  # waits for the in-flight push

    asyncio.run(run())
    assert be.loop_ran, "the event loop was blocked until the push gave up"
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
        await _pushed(pusher)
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
        await _pushed(pusher)             # timer fires, push fails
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
    while not sync_mod._full_sync_lock.locked():
        time.sleep(0.005)
    result = asyncio.run(sync_mod.leave_sync(P(), timeout=5.0))
    t.join()
    assert order == ["full sync done", "flush"]
    assert result["pulled"] == 0 and result["error"] is None
    assert not sync_mod._full_sync_lock.locked()


def test_leave_sync_answers_before_the_frontend_gives_up():
    """Review 2026-12-08 §6: a loop sync holding the lock longer than the
    frontend's 15 s quit timeout must not keep leave_sync waiting past it.
    The pusher still flushes."""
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
    while not sync_mod._full_sync_lock.locked():
        time.sleep(0.005)
    started = time.monotonic()
    result = asyncio.run(sync_mod.leave_sync(P(), timeout=0.3))
    waited = time.monotonic() - started
    release.set()
    t.join()
    assert result["pushed"] == 2
    assert waited < 3, "gave up waiting at the timeout"
    assert not sync_mod._full_sync_lock.locked()


@pytest.mark.parametrize("made", ["refused", "not connected"])
def test_a_push_without_a_backend_stays_pending(tmp_path, caplog, made):
    """When making the backend failed, the title was neither pushed nor
    pending: nothing waits for a debounced push."""
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix")
    be = CountingBackend(tmp_path / "store")
    ready = []

    def make():
        if ready:
            return be
        if made == "refused":
            raise PermissionError(13, "Access is denied")
        return None

    async def run():
        pusher = ProgressPusher(db, make, delay_s=0.01)
        pusher.schedule("movie:603")
        await asyncio.sleep(0)
        await _pushed(pusher)
        assert pusher.unsynced == {"movie:603"}
        assert pending_push_count(db, pusher) == 1
        # Leaving the app doesn't fail on it either.
        assert await pusher.flush(budget_s=5, timeout_s=1) == 0
        ready.append(True)
        assert await pusher.flush() == 1
        return pusher.unsynced

    assert asyncio.run(run()) == set()
    assert ("Access is denied" in caplog.text) == (made == "refused")
