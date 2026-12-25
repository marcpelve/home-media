"""Home is drawn from saved TMDB answers that expired, and the new ones are
fetched behind it (saved_answers_first in app/tmdb.py)."""

import asyncio
import contextlib
import logging
import sqlite3
import time
from datetime import date, timedelta

import httpx
import pytest
from fastapi import FastAPI

import app.tmdb
from app.db import init_db
from app.routers.library import router as watch_router
from app.routers.tmdb import router as tmdb_router
from app.tmdb import TmdbClient, saved_answers_first

DAY = 86_400


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(app.tmdb, "REFRESH_AFTER_S", 0)


def show(tmdb_id, last_episode, **more):
    return {"id": tmdb_id, "name": f"Show {tmdb_id}", "status": "Returning Series",
            "genres": [], "popularity": 1.0,
            "seasons": [{"season_number": 1, "episode_count": 10}],
            "last_episode_to_air": {"season_number": 1, "episode_number": last_episode}, **more}


class Tmdb:
    """TMDB with one answer per path. `gate` holds the answers back."""

    def __init__(self, answers):
        self.answers = answers  # path -> payload, HTTP status or exception
        self.asked = []
        self.gate = asyncio.Event()
        self.gate.set()
        self.now = self.peak = 0

    async def __call__(self, request):
        path = request.url.path.removeprefix("/3/")
        self.asked.append(path)
        self.now += 1
        self.peak = max(self.peak, self.now)
        try:
            await self.gate.wait()
        finally:
            self.now -= 1
        a = self.answers.get(path, 404)
        if isinstance(a, Exception):
            raise a
        return httpx.Response(a, json={}) if isinstance(a, int) else httpx.Response(200, json=a)


def save(db, path, payload, expired_for, ttl=DAY):
    """A saved answer that expired this many seconds ago."""
    client = TmdbClient("token", db)
    client._cache_set(path, payload, ttl)
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE tmdb_cache SET created_at = ? WHERE path = ?",
                     (time.time() - ttl - expired_for, path))
        conn.commit()


def watched(db, tmdb_id, episode, at="2026-12-20 20:00:00"):
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.execute("INSERT INTO watch_progress (title_id, type, season, episode, position_ms, "
                     "duration_ms, completed, completed_at, updated_at) "
                     "VALUES (?, 'tv', 1, ?, 0, 1, 1, ?, ?)", (tmdb_id, episode, at, at))
        conn.commit()


def run(tmp_path, answers, prepare, use):
    """use(tmdb, get, client) against an app with this database and TMDB;
    get(path) -> (status, body)."""
    db = str(tmp_path / "t.db")
    init_db(db)
    prepare(db)

    async def go():
        tmdb = Tmdb(answers)
        http = httpx.AsyncClient(base_url="https://api.themoviedb.org/3",
                                 transport=httpx.MockTransport(tmdb))
        client = TmdbClient("token", db, client=http)
        api = FastAPI()
        api.state.tmdb_client, api.state.db_path = client, db
        api.include_router(tmdb_router)
        api.include_router(watch_router)
        async with http, client, httpx.AsyncClient(
                base_url="http://t", transport=httpx.ASGITransport(api)) as page:
            async def get(path):
                r = await page.get(path)
                return r.status_code, r.json()

            # Nothing here takes long: a wait for a held answer fails the test.
            await asyncio.wait_for(use(tmdb, get, client), 30)

    asyncio.run(go())


async def refreshed(get):
    while True:
        _, st = await get("/watch/refreshed")
        if st["done"]:
            return st["changed"]
        await asyncio.sleep(0.005)


async def settled(client):
    while client._refreshing:
        await asyncio.sleep(0.005)


def cards(body):
    return [(it["title_id"], it["episode"]) for it in body["items"]]


def test_an_episode_from_last_night_shows_after_the_refresh(tmp_path, caplog):
    def prepare(db):
        watched(db, 1, 3)
        watched(db, 2, 3, "2026-12-19 20:00:00")
        save(db, "tv/1", show(1, 3), 3600)  # caught up, as of yesterday
        save(db, "tv/2", show(2, 5), 3600)

    async def use(tmdb, get, client):
        tmdb.gate.clear()
        _, body = await get("/watch")  # without waiting for TMDB
        assert cards(body) == [(2, 4)] and body["refreshing"] == 2
        assert (await get("/watch/refreshed"))[1] == {"done": False, "changed": 0}
        tmdb.gate.set()
        assert await refreshed(get) == 1  # show 2's popularity doesn't count
        _, body = await get("/watch")
        assert cards(body) == [(1, 4), (2, 4)] and body["refreshing"] == 0
        assert (await get("/watch/refreshed"))[1] == {"done": True, "changed": 0}
        assert sorted(tmdb.asked) == ["tv/1", "tv/2"]

    with caplog.at_level(logging.INFO):
        run(tmp_path, {"tv/1": show(1, 4), "tv/2": show(2, 5, popularity=9.0)}, prepare, use)
    said = [r.getMessage() for r in caplog.records if r.name in ("app.library", "app.tmdb")]
    assert said[0].startswith("continue watching: 2 titles, 0 TMDB fetches, ") and said[0].endswith(" ms")
    assert said[1] == "home: Continue Watching used 2 saved answers, fetching the new ones"
    assert said[2].startswith("home: refreshed 2 of 2 saved answers, 1 changed, ")
    assert said[3].startswith("continue watching: 2 titles, 0 TMDB fetches, ") and len(said) == 4


ROWS = {"/tmdb/home": ["trending/all/week"], "/tmdb/popular": ["movie/popular", "tv/popular"],
        "/tmdb/recommendations": ["tv/1/recommendations"]}


@pytest.mark.parametrize("url", ROWS)
def test_the_other_rows_dont_wait_either(tmp_path, url):
    def rows(n):
        return {"results": [{"id": n, "media_type": "tv", "name": "x"}]}

    def prepare(db):
        watched(db, 1, 1)
        save(db, "tv/1", show(1, 3), -3600)
        for path in ROWS[url]:
            save(db, path, rows(50), 2 * DAY)

    async def use(tmdb, get, client):
        tmdb.gate.clear()
        status, old = await get(url)
        assert status == 200 and '"id": 50' in str(old).replace("'", '"')
        tmdb.gate.set()
        await settled(client)
        assert '"id": 60' in str((await get(url))[1]).replace("'", '"')
        assert sorted(tmdb.asked) == ROWS[url]

    run(tmp_path, {p: rows(60) for p in ROWS[url]}, prepare, use)


@pytest.mark.parametrize("url", ["/tmdb/latest", "/tmdb/anime"])
def test_lists_with_the_date_in_their_key_use_yesterdays(tmp_path, monkeypatch, url):
    """Their key is new every day, so today's never has a saved answer."""
    class Yesterday(date):
        @classmethod
        def today(cls):
            return date.today() - timedelta(days=1)

    async def use(tmdb, get, client):
        with monkeypatch.context() as mp:
            mp.setattr("datetime.date", Yesterday)
            await get(url)
        with contextlib.closing(sqlite3.connect(client._db_path)) as conn:
            conn.execute("UPDATE tmdb_cache SET created_at = created_at - ?", (DAY + 3600,))
            conn.commit()
        n = len(tmdb.asked)
        tmdb.answers = dict.fromkeys(tmdb.answers, {"results": [{"id": 60}]})
        tmdb.gate.clear()
        assert "60" not in str(await get(url)) and "50" in str(await get(url))
        tmdb.gate.set()
        await settled(client)
        assert "60" in str(await get(url)) and "50" not in str(await get(url))
        assert len(tmdb.asked) == 2 * n  # once each, though Home was drawn twice

    run(tmp_path, dict.fromkeys(["discover/movie", "discover/tv"], {"results": [{"id": 50}]}),
        lambda db: None, use)


@pytest.mark.parametrize("age", [8 * DAY, None])
def test_too_old_or_nothing_saved_waits_for_tmdb(tmp_path, age):
    def prepare(db):
        watched(db, 1, 3)
        if age:
            save(db, "tv/1", show(1, 3), age)

    async def use(tmdb, get, client):
        _, body = await get("/watch")
        assert cards(body) == [(1, 4)] and body["refreshing"] == 0
        assert client.network_fetches == 1

    run(tmp_path, {"tv/1": show(1, 4)}, prepare, use)


def test_a_titles_page_still_waits_for_the_new_answer(tmp_path):
    def prepare(db):
        save(db, "tv/1", show(1, 3), 3600)
        save(db, "tv/1/external_ids", {"imdb_id": "tt1"}, -3600)

    async def use(tmdb, get, client):
        with saved_answers_first() as saved:
            pass
        _, body = await get("/tmdb/title/1?type=tv")
        assert body["last_episode_to_air"]["episode_number"] == 4
        assert not client._refreshing and not saved.refreshes

    run(tmp_path, {"tv/1": show(1, 4)}, prepare, use)


def test_four_at_a_time_and_no_pile_up(tmp_path, caplog):
    ids = range(1, 21)

    def prepare(db):
        for i in ids:
            watched(db, i, 3)
            save(db, f"tv/{i}", show(i, 5), 3600)

    async def use(tmdb, get, client):
        tmdb.gate.clear()
        for _ in range(3):  # Home drawn three times meanwhile
            _, body = await get("/watch")
            assert len(body["items"]) == 20 and body["refreshing"] == 20
        while tmdb.now < 4:
            await asyncio.sleep(0.005)
        tmdb.gate.set()
        await refreshed(get)
        assert tmdb.peak == 4 and len(tmdb.asked) == 20

    with caplog.at_level(logging.INFO, logger="app.tmdb"):
        run(tmp_path, {f"tv/{i}": show(i, 5) for i in ids}, prepare, use)
    said = [r.getMessage() for r in caplog.records if r.name == "app.tmdb"]
    assert len(said) == 1 and said[0].startswith("home: refreshed 20 of 20 saved answers, 0 changed")


@pytest.mark.parametrize("answer, stops, error", [
    (httpx.ConnectError("offline"), True, "ConnectError"),
    (401, True, "HTTP 401"),
    (429, True, "HTTP 429"),
    (503, False, "HTTP 503"),  # may be about one title: the others are asked
])
def test_failures_are_one_line_and_home_keeps_its_answers(tmp_path, caplog, answer, stops, error):
    ids = range(1, 21)

    def prepare(db):
        for i in ids:
            watched(db, i, 3)
            save(db, f"tv/{i}", show(i, 5), 3600)

    async def use(tmdb, get, client):
        _, body = await get("/watch")
        assert len(body["items"]) == 20 and body["refreshing"] == 20
        assert await refreshed(get) == 0
        if not stops:
            assert len(tmdb.asked) == 20
            return
        assert len(tmdb.asked) <= 4  # those under way, then no more
        tmdb.asked.clear()
        _, body = await get("/watch")  # nor when Home is drawn again
        assert len(body["items"]) == 20 and body["refreshing"] == 0
        assert not tmdb.asked

    with caplog.at_level(logging.INFO):
        run(tmp_path, {f"tv/{i}": answer for i in ids}, prepare, use)
    said = [r for r in caplog.records if r.name == "app.tmdb"]
    assert len(said) == 1 and said[0].levelname == "WARNING"
    assert said[0].getMessage().startswith("home: refreshed 0 of 20 saved answers, 0 changed, ")
    assert said[0].getMessage().endswith(f"(first error: {error})")


def test_a_title_gone_from_tmdb_leaves_home(tmp_path, caplog):
    """As it did when Home waited, though its old answer is still saved."""
    def prepare(db):
        watched(db, 1, 3)
        save(db, "tv/1", show(1, 5), 3600)

    async def use(tmdb, get, client):
        assert cards((await get("/watch"))[1]) == [(1, 4)]
        assert await refreshed(get) == 1
        _, body = await get("/watch")
        assert body == {"items": [], "refreshing": 0}

    with caplog.at_level(logging.WARNING):
        run(tmp_path, {}, prepare, use)
    assert not caplog.records


def test_closing_doesnt_wait_for_the_new_answers(tmp_path, caplog):
    def prepare(db):
        for i in range(1, 11):
            watched(db, i, 3)
            save(db, f"tv/{i}", show(i, 5), 3600)

    async def use(tmdb, get, client):
        tmdb.gate.clear()
        await get("/watch")
        while not tmdb.now:
            await asyncio.sleep(0.005)
        await client.close()  # TMDB never answers
        assert tmdb.now == 0 and not client._refreshing
        assert (await get("/watch/refreshed"))[1] == {"done": True, "changed": 0}

    with caplog.at_level(logging.INFO, logger="app.tmdb"):
        run(tmp_path, {}, prepare, use)
    assert not [r for r in caplog.records if r.name == "app.tmdb"]


def test_the_cleanup_at_start_keeps_what_home_can_use(tmp_path):
    db = str(tmp_path / "t.db")
    init_db(db)
    limit = app.tmdb.SAVED_OK_S
    yesterday = "discover/tv?first_air_date.lte=2026-12-24"
    for path in ("trending/all/week", "tv/1", yesterday):
        save(db, path, {}, limit - 60)
    client = TmdbClient("token", db)
    assert client.prune_cache() == 0
    today = yesterday.replace("24", "25")
    assert all(client._cache_recent(p) for p in ("trending/all/week", "tv/1", yesterday, today))
