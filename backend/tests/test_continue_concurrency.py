"""Continue Watching looks titles up a few at a time (v0.3.0 item 10).

continue_watching() resolves its titles on TMDB with at most CW_CONCURRENCY
lookups in flight, without the external_ids request, and must give exactly
what the old one-at-a-time loop gave: same cards, same order, a failing
title dropping only its own card.
"""

import asyncio
import logging
import sqlite3

import httpx
import pytest

from app.db import init_db
from app.routers.library import CW_CONCURRENCY, continue_watching
from app.tmdb import TmdbClient


def _db(tmp_path, n_shows=10, n_movies=4):
    """n_shows shows with S1E1 in progress and n_movies movies in progress,
    each watched at a different time (title i most recent = highest i)."""
    db = str(tmp_path / "cw.db")
    init_db(db)
    conn = sqlite3.connect(db)
    for i in range(1, n_shows + 1):
        conn.execute(
            "INSERT INTO watch_progress (title_id, type, season, episode, position_ms, "
            "duration_ms, completed, updated_at) VALUES (?, 'tv', 1, 1, 5000, 60000, 0, ?)",
            (i, f"2026-12-01 10:{i:02d}:00"))
    for j in range(n_movies):
        mid = 1000 + j
        conn.execute(
            "INSERT INTO watch_progress (title_id, type, season, episode, position_ms, "
            "duration_ms, completed, updated_at) VALUES (?, 'movie', NULL, NULL, 9000, 90000, 0, ?)",
            (mid, f"2026-12-01 11:{j:02d}:00"))
    conn.commit()
    conn.close()
    return db


class RecordingTmdb:
    """Delays each lookup and records the peak number in flight."""

    def __init__(self, delay=0.02, fail=(), delays=None):
        self.delay, self.fail, self.delays = delay, set(fail), delays or {}
        self.in_flight = self.peak = 0
        self.calls = []
        self.network_fetches = 0

    async def title_typed(self, tmdb_id, media_type, need_imdb=True):
        self.calls.append((tmdb_id, media_type, need_imdb))
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            await asyncio.sleep(self.delays.get(tmdb_id, self.delay))
            self.network_fetches += 1
            if tmdb_id in self.fail:
                raise httpx.ConnectError("offline")
            return {"name" if media_type == "tv" else "title": f"T{tmdb_id}", "_type": media_type}
        finally:
            self.in_flight -= 1


def _run(coro):
    return asyncio.run(coro)


def test_at_most_four_lookups_at_once(tmp_path):
    db = _db(tmp_path)
    client = RecordingTmdb()
    items = _run(continue_watching(db, client))
    assert CW_CONCURRENCY == 4
    assert client.peak == 4
    assert len(items) == 14


def test_same_items_and_order_as_one_at_a_time(tmp_path):
    db = _db(tmp_path)
    # Uneven delays so lookups finish out of order.
    delays = {i: 0.05 if i % 3 == 0 else 0.005 for i in list(range(1, 11)) + [1000, 1001, 1002, 1003]}
    sequential = _run(continue_watching(db, RecordingTmdb(delays=delays), concurrency=1))
    parallel = _run(continue_watching(db, RecordingTmdb(delays=delays)))
    assert parallel == sequential
    assert [it["title_id"] for it in parallel][:3] == [1003, 1002, 1001]  # most recent first


def test_one_failing_title_drops_only_its_card(tmp_path):
    db = _db(tmp_path)
    items = _run(continue_watching(db, RecordingTmdb(fail={3, 1001})))
    ids = {it["title_id"] for it in items}
    assert 3 not in ids and 1001 not in ids
    assert len(ids) == 12


def test_no_imdb_lookup_by_default(tmp_path):
    db = _db(tmp_path, n_shows=2, n_movies=1)
    client = RecordingTmdb()
    _run(continue_watching(db, client))
    assert {need for _, _, need in client.calls} == {False}


def test_timing_line_is_logged(tmp_path, caplog):
    db = _db(tmp_path, n_shows=3, n_movies=0)
    with caplog.at_level(logging.INFO, logger="app.library"):
        _run(continue_watching(db, RecordingTmdb()))
    line = next(r.getMessage() for r in caplog.records if r.name == "app.library")
    assert line.startswith("continue watching: 3 titles, 3 TMDB fetches, ")
    assert line.endswith(" ms")


# --- The real client: need_imdb=False makes no external_ids request -------

def test_title_typed_without_imdb_skips_external_ids(tmp_path):
    db = str(tmp_path / "t.db")
    init_db(db)
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/external_ids"):
            return httpx.Response(200, json={"imdb_id": "tt1"})
        return httpx.Response(200, json={"id": 5, "name": "Show", "status": "Ended"})

    async def go():
        http = httpx.AsyncClient(base_url="https://api.themoviedb.org/3",
                                 transport=httpx.MockTransport(handler))
        tmdb = TmdbClient(token="x", db_path=db, client=http)
        lean = await tmdb.title_typed(5, "tv", need_imdb=False)
        before = list(paths)
        full = await tmdb.title_typed(5, "tv")  # details cached, imdb fetched now
        await http.aclose()
        return lean, before, full, tmdb.network_fetches

    lean, before, full, fetches = _run(go())
    assert before == ["/3/tv/5"]
    assert "imdb_id" not in lean or lean["imdb_id"] is None
    assert full["imdb_id"] == "tt1"
    assert paths == ["/3/tv/5", "/3/tv/5/external_ids"]
    assert fetches == 2
