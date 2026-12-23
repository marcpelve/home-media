"""Closing the app: the quit push has its own Drive budget (review
2026-12-10 §1).

The frontend gives the quit sync 15 s (QUIT_SYNC_TIMEOUT_MS) and the shell
kills the backend 5 s after asking it to stop. With the full sync's 15 s
timeout and read retry, a slow Drive made one push take up to ~105 s, and
a kill between a title's delete and its create left that title with no doc
on Drive. These tests use the in-memory Drive from test_storage_drive.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time

import httpx
import pytest

from app import sync
from app.db import init_db
from app.storage import (DRIVE_TIMEOUT, DriveBackend, WriteSkipped, build_doc,
                         create_backend)
from app.sync import ProgressPusher, leave_sync
from tests.test_storage_drive import (BASE_URL, ROOT, TOKEN, UPLOAD_BASE_URL,
                                      InMemoryDrive)


def _backend(handler, timeout=DRIVE_TIMEOUT, get_tries=2) -> DriveBackend:
    transport = httpx.MockTransport(handler)
    return DriveBackend(
        TOKEN, ROOT,
        client=httpx.Client(base_url=BASE_URL, transport=transport),
        upload_client=httpx.Client(base_url=UPLOAD_BASE_URL, transport=transport),
        timeout=timeout, get_tries=get_tries)


def _slow(drv: InMemoryDrive, delay_s: float):
    """Every request takes *delay_s* (outside the fake's lock, so parallel
    pushes overlap the way they would on a slow network)."""
    def handler(request):
        time.sleep(delay_s)
        return drv.handler(request)
    return handler


def _doc(tmdb_id: int) -> dict:
    return build_doc(tmdb_id=tmdb_id, type="movie",
                     title={"title": f"Movie {tmdb_id}",
                            "updated_at": "2026-12-10 10:00:00"},
                     watch=[], device=None)


def _json_files(drv: InMemoryDrive) -> list[str]:
    return sorted(f["name"] for f in drv.files.values()
                  if f["mimeType"] == "application/json")


# --- DriveBackend ------------------------------------------------------------

def test_a_write_too_close_to_its_deadline_changes_nothing():
    drv = InMemoryDrive()
    be = _backend(drv.handler, timeout=httpx.Timeout(3.0), get_tries=1)
    be.write_title("movie:603", _doc(603))
    before = dict(drv.files)
    sent = len(drv.requests)
    # 6 s are needed after the delete (POST + PUT at 3 s each); 2 s are left.
    with pytest.raises(WriteSkipped):
        be.write_title("movie:603", _doc(603), deadline=time.monotonic() + 2.0)
    assert drv.files == before
    assert ("DELETE" not in [m for m, _ in drv.requests[sent:]])
    # With time to spare it writes.
    be.write_title("movie:603", _doc(603), deadline=time.monotonic() + 60.0)
    assert _json_files(drv) == ["603.json"]


def test_the_quit_backend_has_a_short_timeout_and_no_retry():
    b = create_backend({"storage_backend": "drive",
                        "drive_access_token": TOKEN,
                        "drive_root_folder_id": ROOT},
                       timeout=httpx.Timeout(3.0))
    assert b.client.timeout.read == 3.0
    assert b.upload_client.timeout.read == 3.0
    assert b._get_tries == 1
    b.client.close()
    b.upload_client.close()


def test_the_quit_backend_doesnt_retry_a_read_that_timed_out():
    drv = InMemoryDrive()
    _backend(drv.handler).write_title("movie:603", _doc(603))
    left = {"n": 1}

    def handler(request):
        if request.url.params.get("alt") == "media" and left["n"]:
            left["n"] -= 1
            raise httpx.ReadTimeout("The read operation timed out",
                                    request=request)
        return drv.handler(request)

    with pytest.raises(httpx.ReadTimeout):
        _backend(handler, timeout=httpx.Timeout(3.0), get_tries=1).read_title(
            "movie:603")


# --- leave_sync ---------------------------------------------------------------

def _add_titles(db, ids) -> None:
    conn = sqlite3.connect(str(db))
    try:
        for i in ids:
            conn.execute(
                "INSERT INTO titles (tmdb_id, type, title, updated_at) "
                "VALUES (?, 'movie', ?, '2026-12-10 11:00:00')", (i, f"Movie {i}"))
        conn.commit()
    finally:
        conn.close()


def test_leaving_on_a_slow_drive_stays_within_the_budget(tmp_path, monkeypatch):
    """96 changed titles on a Drive that takes 0.3 s per request: leaving
    returns about when the budget runs out instead of pushing them all,
    the rest stay unsynced for the next full sync, and every title still
    has its doc on Drive (no delete without its create)."""
    db = tmp_path / "d.db"
    init_db(db)
    ids = list(range(1001, 1097))
    _add_titles(db, ids)
    drv = InMemoryDrive()
    fast = _backend(drv.handler)
    for i in ids:  # every title already has a doc on Drive
        fast.write_title(f"movie:{i}", _doc(i))
    monkeypatch.setattr(sync, "LEAVE_SYNC_BUDGET_S", 1.5)
    monkeypatch.setattr(sync, "QUIT_HTTP_TIMEOUT_S", 0.2)
    made = []

    def quick(timeout_s):
        made.append(timeout_s)
        return _backend(_slow(drv, 0.3), timeout=httpx.Timeout(timeout_s),
                        get_tries=1)

    async def run():
        pusher = ProgressPusher(db, lambda: _backend(_slow(drv, 0.3)),
                                delay_s=60, make_quick_backend=quick)
        for i in ids:
            pusher.schedule(f"movie:{i}")
        await asyncio.sleep(0.05)  # let the timers be set
        start = time.monotonic()
        result = await leave_sync(pusher)
        return result, time.monotonic() - start, pusher.unsynced

    result, elapsed, unsynced = asyncio.run(run())
    assert made == [0.2]
    # About 2 s; all 96, which is what happens without the budget, take over
    # 14 s. The limit is far from both: GitHub's machines can stall for
    # seconds.
    assert elapsed < 8.0
    assert unsynced, "some titles should be left for the next sync"
    assert result["pushed"] + len(unsynced) == len(ids)
    assert result["error"] == f"{len(unsynced)} title(s) not pushed"
    assert _json_files(drv) == sorted(f"{i}.json" for i in ids)


def test_a_flush_with_no_time_left_pushes_nothing_and_keeps_the_keys(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_titles(db, [603])
    drv = InMemoryDrive()

    async def run():
        pusher = ProgressPusher(db, lambda: _backend(drv.handler), delay_s=60,
                                make_quick_backend=lambda t: _backend(drv.handler))
        pusher.schedule("movie:603")
        await asyncio.sleep(0.05)
        n = await pusher.flush(budget_s=0.0, timeout_s=1.5)
        return n, pusher.unsynced

    n, unsynced = asyncio.run(run())
    assert n == 0
    assert unsynced == {"movie:603"}
    assert _json_files(drv) == []


def test_a_flush_without_a_budget_still_uses_the_normal_backend(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_titles(db, [603])
    drv = InMemoryDrive()
    used = []

    def normal():
        used.append("normal")
        return _backend(drv.handler)

    def quick(t):
        used.append("quick")
        return _backend(drv.handler)

    async def run():
        pusher = ProgressPusher(db, normal, delay_s=60, make_quick_backend=quick)
        pusher.schedule("movie:603")
        await asyncio.sleep(0.05)
        return await pusher.flush()

    assert asyncio.run(run()) == 1
    assert used == ["normal"]


def test_leaving_doesnt_wait_past_the_budget_for_a_running_push(tmp_path, monkeypatch):
    """A debounced push already running (full timeouts) is waited for only
    until the budget runs out."""
    db = tmp_path / "d.db"
    init_db(db)
    _add_titles(db, [603])
    release = threading.Event()
    drv = InMemoryDrive()

    def stuck(request):
        release.wait(30)
        return drv.handler(request)

    monkeypatch.setattr(sync, "LEAVE_SYNC_BUDGET_S", 0.5)

    async def run():
        pusher = ProgressPusher(db, lambda: _backend(stuck), delay_s=0.01,
                                make_quick_backend=lambda t: _backend(drv.handler))
        pusher.schedule("movie:603")
        await asyncio.sleep(0.2)  # the debounced push is now running, stuck
        start = time.monotonic()
        result = await leave_sync(pusher)
        elapsed = time.monotonic() - start
        release.set()
        await asyncio.sleep(0.2)
        return result, elapsed

    result, elapsed = asyncio.run(run())
    assert elapsed < 10
