"""v0.3.0 item 2: scraped sources are cached for 30 minutes, strictly per
title (tmdb_id, type, season, episode).

Router tests fake TMDB (title_typed / title, shaped like TmdbClient's: the
details carry `_type`) and Cocoscrapers (a counting `scrape`), and Torbox's
check_cached. SourceCache tests drive the shared in-flight scrape directly.
"""

from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.source_cache import SourceCache, make_key

MOVIE = {"id": 79744, "title": "Susanna", "release_date": "1957-01-01",
         "external_ids": {"imdb_id": "tt0001"}, "aliases": []}
SHOW = {"id": 79744, "name": "The Rookie", "first_air_date": "2018-10-16",
        "external_ids": {"imdb_id": "tt0002"}, "aliases": []}


class FakeTmdb:
    async def title_typed(self, tmdb_id, media_type):
        d = dict(SHOW if media_type == "tv" else MOVIE)
        d["_type"] = media_type
        return d

    async def title(self, tmdb_id):  # movie-first, like TmdbClient.title
        return await self.title_typed(tmdb_id, "movie")


class FakeTorbox:
    def __init__(self):
        self.cached = set()

    async def check_cached(self, h):
        return h in self.cached

    async def check_cached_many(self, hashes):
        return {h: await self.check_cached(h) for h in hashes}


@pytest.fixture
def env(tmp_path):
    from app.routers.sources import router

    app = FastAPI()
    app.include_router(router)
    app.state.db_path = str(tmp_path / "s.db")
    app.state.tmdb_client = FakeTmdb()
    app.state.torbox_client = FakeTorbox()
    scrapes = []

    def fake_scrape(data):
        scrapes.append(data)
        tag = data.get("tvshowtitle") or data.get("title")
        if "season" in data:
            tag += f" S{data['season']}E{data['episode']}"
        return [{"hash": f"{tag}-h0", "quality": "1080p", "provider": "fake"}]

    with patch("app.routers.sources.scrape", side_effect=fake_scrape):
        yield {"client": TestClient(app), "app": app, "scrapes": scrapes}


def post(env, tmdb_id, **body):
    r = env["client"].post(f"/sources/{tmdb_id}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_movie_and_show_with_the_same_id_are_separate(env):
    m = post(env, 79744, media_type="movie")
    t = post(env, 79744, media_type="tv", season=1, episode=1)
    assert len(env["scrapes"]) == 2
    assert m["sources"][0]["hash"].startswith("Susanna")
    assert t["sources"][0]["hash"].startswith("The Rookie")
    # Each comes back from its own entry.
    m2 = post(env, 79744, media_type="movie")
    t2 = post(env, 79744, media_type="tv", season=1, episode=1)
    assert len(env["scrapes"]) == 2
    assert m2["sources"][0]["hash"] == m["sources"][0]["hash"]
    assert t2["sources"][0]["hash"] == t["sources"][0]["hash"]


def test_episodes_are_separate(env):
    a = post(env, 79744, media_type="tv", season=1, episode=1)
    b = post(env, 79744, media_type="tv", season=1, episode=2)
    assert len(env["scrapes"]) == 2
    assert a["sources"][0]["hash"] != b["sources"][0]["hash"]


def test_second_request_within_ttl_does_not_scrape(env):
    first = post(env, 79744, media_type="tv", season=2, episode=3)
    second = post(env, 79744, media_type="tv", season=2, episode=3)
    assert len(env["scrapes"]) == 1
    assert first["from_cache"] is False
    assert second["from_cache"] is True
    assert second["sources"] == first["sources"]


def test_expired_entry_scrapes_again(env):
    now = [1000.0]
    env["app"].state.source_cache = SourceCache(clock=lambda: now[0])
    post(env, 100, media_type="movie")
    now[0] += 1799
    assert post(env, 100, media_type="movie")["from_cache"] is True
    now[0] += 2
    assert post(env, 100, media_type="movie")["from_cache"] is False
    assert len(env["scrapes"]) == 2


def test_refresh_rescrapes_and_replaces(env):
    post(env, 100, media_type="movie")
    r = post(env, 100, media_type="movie", refresh=True)
    assert r["from_cache"] is False
    assert len(env["scrapes"]) == 2
    assert post(env, 100, media_type="movie")["from_cache"] is True
    assert len(env["scrapes"]) == 2


def test_response_echoes_its_key(env):
    t = post(env, 79744, media_type="tv", season=1, episode=2)
    assert t["key"] == {"tmdb_id": 79744, "type": "tv", "season": 1, "episode": 2}
    # A movie never carries season/episode, even if the request sent them.
    m = post(env, 79744, media_type="movie", season=1, episode=2)
    assert m["key"] == {"tmdb_id": 79744, "type": "movie", "season": None, "episode": None}


def test_key_uses_the_resolved_type_without_media_type(env):
    r = post(env, 79744)
    assert r["key"]["type"] == "movie"


def test_torbox_flags_are_recomputed_on_a_hit(env):
    first = post(env, 100, media_type="movie")
    assert first["sources"][0]["cached"] is False
    env["app"].state.torbox_client.cached.add(first["sources"][0]["hash"])
    second = post(env, 100, media_type="movie")
    assert second["from_cache"] is True
    assert second["sources"][0]["cached"] is True


def test_empty_results_are_not_cached(env):
    with patch("app.routers.sources.scrape", side_effect=lambda d: (env["scrapes"].append(d), [])[1]):
        post(env, 100, media_type="movie")
        r = post(env, 100, media_type="movie")
    assert r["count"] == 0 and r["from_cache"] is False
    assert len(env["scrapes"]) == 2


def test_failed_scrape_is_not_cached(env):
    def boom(d):
        env["scrapes"].append(d)
        raise RuntimeError("scraper broke")

    client = TestClient(env["app"], raise_server_exceptions=False)
    with patch("app.routers.sources.scrape", side_effect=boom):
        assert client.post("/sources/100", json={"media_type": "movie"}).status_code == 500
    assert post(env, 100, media_type="movie")["from_cache"] is False


def test_concurrent_requests_share_one_scrape(env):
    gate = threading.Event()
    calls = []

    def slow_scrape(d):
        calls.append(d)
        gate.wait(5)
        return [{"hash": "x", "quality": "1080p"}]

    results = []

    # One TestClient session = one event loop for both requests (a bare
    # TestClient starts a loop per request, which no real server does).
    with TestClient(env["app"]) as client, \
            patch("app.routers.sources.scrape", side_effect=slow_scrape):
        def hit():
            results.append(client.post("/sources/100", json={"media_type": "movie"}).json())

        threads = [threading.Thread(target=hit) for _ in range(2)]
        for t in threads:
            t.start()
        time.sleep(0.5)
        gate.set()
        for t in threads:
            t.join(10)
    assert len(calls) == 1
    assert len(results) == 2 and all(r["count"] == 1 for r in results)


# -- SourceCache directly ----------------------------------------------------

def test_cancelled_request_still_fills_the_cache():
    async def run():
        cache = SourceCache()
        key = make_key(5, "tv", 1, 1)
        started = asyncio.Event()
        release = asyncio.Event()
        n = 0

        async def factory():
            nonlocal n
            n += 1
            started.set()
            await release.wait()
            return [{"hash": "h", "cached": True}]

        req = asyncio.ensure_future(cache.get_or_scrape(key, factory))
        await started.wait()
        req.cancel()  # the frontend aborted the request
        with pytest.raises(asyncio.CancelledError):
            await req
        release.set()
        for _ in range(5):
            await asyncio.sleep(0)
        hit = cache.get(key)
        assert hit is not None
        assert hit[0] == [{"hash": "h"}]  # stored without the Torbox flag
        results, from_cache, _ = await cache.get_or_scrape(key, factory)
        assert from_cache is True and n == 1

    asyncio.run(run())


def test_play_mid_prefetch_joins_the_same_scrape():
    async def run():
        cache = SourceCache()
        key = make_key(5, "movie", None, None)
        release = asyncio.Event()
        n = 0

        async def factory():
            nonlocal n
            n += 1
            await release.wait()
            return [{"hash": "h"}]

        a = asyncio.ensure_future(cache.get_or_scrape(key, factory))
        await asyncio.sleep(0)
        b = asyncio.ensure_future(cache.get_or_scrape(key, factory, refresh=True))
        await asyncio.sleep(0)
        release.set()
        ra, rb = await a, await b
        assert n == 1
        assert ra[0] == rb[0] == [{"hash": "h"}]

    asyncio.run(run())


def test_lru_bound():
    cache = SourceCache(max_entries=2)
    for i in range(3):
        cache.put(make_key(i, "movie", None, None), [{"hash": str(i)}])
    assert cache.get(make_key(0, "movie", None, None)) is None
    assert cache.get(make_key(2, "movie", None, None)) is not None


def test_movie_key_drops_season_and_episode():
    assert make_key(1, "movie", 1, 2) == (1, "movie", None, None)
    assert make_key(1, "tv", 1, 2) != make_key(1, "movie", 1, 2)
