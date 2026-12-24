"""Fixes from the code review of 2026-12-23 (v0.4.5)."""

import asyncio
import sqlite3
import time

import httpx
import pytest

from app import library
from app.db import init_db
from app.downloads import DownloadManager
from app.tmdb import TmdbClient
from app.torbox import pick_file


# --- the right episode from a season pack -------------------------------------

def _files(*names):
    return [{"file_id": i, "name": n, "size": 100 + i} for i, n in enumerate(names)]


@pytest.mark.parametrize("names,want", [
    (["Show - 101.mkv", "Show - 102.mkv", "Show - 103.mkv"], 1),
    (["show.102.1080p.x264.mkv", "show.103.1080p.x264.mkv"], 0),
    (["01 - Pilot.mkv", "02 - Two.mkv", "03 - Three.mkv"], 1),
    (["01.mkv", "02.mp4", "03.mkv"], 1),
    (["Show Episode 1.mkv", "Show Episode 2.mkv", "Show Episode 12.mkv"], 1),
    (["Show E01 1080p.mkv", "Show E02 1080p.mkv"], 1),
    (["Series Part 1.mkv", "Series Part 2.mkv"], 1),
    (["Show - 01 [1080p].mkv", "Show - 02 [1080p].mkv"], 1),
    # Several episodes in one file.
    (["Show.S01E01E02.mkv", "Show.S01E03.mkv"], 0),
    (["Show.S01E01-E03.mkv", "Show.S01E04.mkv"], 0),
    (["Show.S01E01-02.mkv", "Show.S01E03-04.mkv"], 0),
    # A show with a number for a name.
    (["24 - 101.mkv", "24 - 102.mkv"], 1),
    (["2 Broke Girls 101.mkv", "2 Broke Girls 102.mkv"], 1),
    # Several seasons: the folder decides.
    (["Show/Season 1/02.mkv", "Show/Season 2/02.mkv"], 0),
    (["Show/S02/Episode 2.mkv", "Show/S01/Episode 2.mkv"], 1),
])
def test_s1e2_is_found_in_other_naming_styles(names, want):
    assert pick_file(_files(*names), 1, 2)["file_id"] == want


@pytest.mark.parametrize("names", [
    ["Show.S01E03.mkv", "Show.S01E04.mkv"],
    ["Show.S02E02.mkv", "Show.S02E03.mkv"],
    ["Show.2024.01.05.mkv", "Show.2024.01.06.mkv"],
    ["Show.S01E01-1080p.mkv", "Show.S01E03-1080p.mkv"],
    ["Show.S01E03.Part 2.mkv", "Show.S01E04.mkv"],
    ["Show/Season 2/01.mkv", "Show/Season 2/02.mkv"],
    ["Alpha x264.mkv", "Beta x264 5.1.mkv"],
])
def test_no_file_rather_than_another_episode(names):
    """It played the largest file: S1E4 for S1E2."""
    assert pick_file(_files(*names), 1, 2) is None


def test_numbers_that_arent_episodes_are_ignored():
    assert pick_file(_files("a h.264.mkv", "b h.264.mkv"), 2, 64) is None
    assert pick_file(_files("a 720p.mkv", "b.mkv"), 7, 20) is None
    assert pick_file(_files("Show 5.1.mkv", "Show 2.0.mkv"), 1, 1) is None


def test_a_single_file_is_still_played():
    assert pick_file(_files("Whatever.mkv", "sample.mkv"), 1, 2)["file_id"] == 0


# --- looking at a title doesn't change it ---------------------------------------

META = {"_type": "tv", "name": "The Rookie", "first_air_date": "2018-10-16",
        "poster_path": "/p.jpg", "backdrop_path": "/b.jpg", "overview": "Cops."}


def _title(db):
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT title, overview, updated_at FROM titles").fetchone()
    finally:
        conn.close()


def test_an_unchanged_title_keeps_its_timestamp(tmp_path):
    db = str(tmp_path / "t.db")
    init_db(db)
    library.upsert_title(db, 79744, META)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE titles SET updated_at = '2026-01-01 00:00:00'")
    conn.commit()
    conn.close()
    library.upsert_title(db, 79744, META)
    library.upsert_title(db, 79744, {**META, "overview": None})  # left out: kept
    assert _title(db) == ("The Rookie", "Cops.", "2026-01-01 00:00:00")
    library.upsert_title(db, 79744, {**META, "overview": "New."})
    title, overview, at = _title(db)
    assert overview == "New." and at > "2026-01-01 00:00:00"


# --- TMDB unreachable, and old answers ------------------------------------------

def _tmdb(db, handler):
    return TmdbClient(token="t", db_path=db, client=httpx.AsyncClient(
        base_url="https://api.themoviedb.org/3", transport=httpx.MockTransport(handler)))


def _expire(db, path, days):
    conn = sqlite3.connect(db)
    conn.execute("UPDATE tmdb_cache SET created_at = ? - ttl_seconds WHERE path = ?",
                 (time.time() - days * 86_400, path))
    conn.commit()
    conn.close()


@pytest.mark.parametrize("answer", [httpx.ReadTimeout("slow"), 500, 429])
def test_the_saved_copy_is_used_when_tmdb_cant_answer(tmp_path, answer):
    db = str(tmp_path / "t.db")
    init_db(db)
    asked = []

    def handler(request):
        asked.append(request.url.path)
        if isinstance(answer, int):
            return httpx.Response(answer)
        raise answer

    client = _tmdb(db, handler)
    for i in (1, 2, 3):
        client._cache_set(f"tv/{i}", {"id": i, "name": "Kept"}, 60)
        _expire(db, f"tv/{i}", 3)

    async def run():
        return [(await client.title_typed(i, "tv", need_imdb=False))["name"] for i in (1, 2, 3)]

    assert asyncio.run(run()) == ["Kept"] * 3
    # No answer at all: the next ones don't wait for a timeout each.
    assert len(asked) == (3 if isinstance(answer, int) else 1)


def test_tmdb_is_asked_again_after_a_while(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    init_db(db)
    client = _tmdb(db, lambda r: httpx.Response(200, json={"id": 1, "name": "New"}))
    client._cache_set("tv/1", {"id": 1, "name": "Kept"}, 60)
    _expire(db, "tv/1", 3)
    client._offline_until = time.monotonic() + 30

    async def name():
        return (await client.title_typed(1, "tv", need_imdb=False))["name"]

    assert asyncio.run(name()) == "Kept"
    client._offline_until = time.monotonic() - 1
    assert asyncio.run(name()) == "New"


def test_a_missing_title_or_a_bad_key_still_fails(tmp_path):
    db = str(tmp_path / "t.db")
    init_db(db)
    for status in (404, 401):
        client = _tmdb(db, lambda r, status=status: httpx.Response(status))
        client._cache_set("tv/1", {"id": 1}, 60)
        _expire(db, "tv/1", 3)
        with pytest.raises(httpx.HTTPStatusError):
            asyncio.run(client.title_typed(1, "tv", need_imdb=False))


def test_old_answers_are_removed_and_title_details_kept(tmp_path):
    db = str(tmp_path / "t.db")
    init_db(db)
    client = _tmdb(db, lambda r: httpx.Response(500))
    for path, days in {"search/tv?query=a": 8, "search/tv?query=b": 6, "discover/tv?air_date.gte=x": 30,
                       "tv/1": 400, "movie/2": 400, "tv/1/season/1": 91, "tv/1/season/2": 89,
                       "tv/1/external_ids": 100, "movie/2/recommendations": 100,
                       "tv/episode_group/5b1c": 100, "movie/popular": 100}.items():
        client._cache_set(path, {"p": path}, 60)
        _expire(db, path, days)
    assert client.prune_cache() == 7
    conn = sqlite3.connect(db)
    left = {r[0] for r in conn.execute("SELECT path FROM tmdb_cache")}
    conn.close()
    assert left == {"search/tv?query=b", "tv/1", "movie/2", "tv/1/season/2"}


# --- a download that was complete when it was stopped -----------------------------

@pytest.mark.parametrize("total,status,left", [(5, "done", True), (9, "failed", False)])
def test_resuming_a_complete_file(tmp_path, total, status, left):
    """The server answers 416 (nothing after the last byte). It failed the
    same way on every retry."""
    db = tmp_path / "dl.db"
    init_db(db)
    dest = tmp_path / "downloads" / "aabbccdd-file.mkv"
    dest.parent.mkdir()
    dest.write_bytes(b"hello")
    h = "aabbccdd" * 5
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO downloads (title_id, type, hash, file_path, status) "
                 "VALUES (0, 'movie', ?, ?, 'failed')", (h, str(dest)))
    conn.commit()
    conn.close()
    http = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(416, headers={"content-range": f"bytes */{total}"})))
    mgr = DownloadManager(db_path=db, dest_dir=dest.parent, client=http)

    async def run():
        async with mgr:
            mgr.start(h, "https://cdn.example.com/file.mkv", filename="file.mkv")
            await mgr.wait_all()
            return mgr.list()

    rows = asyncio.run(run())
    assert rows[0]["status"] == status and dest.exists() is left


# --- v0.5.0: a new install without a TMDB key (review 2026-12-23 §3) ---------

def test_without_a_tmdb_key_nothing_is_sent_or_warned(tmp_path, caplog):
    import httpx

    from app.tmdb import TmdbClient, TmdbNotConfigured
    db = str(tmp_path / "k.db")
    init_db(db)
    sent = []

    def answer(request):
        sent.append(request.headers["Authorization"])
        return httpx.Response(200, json={"id": 9, "name": "Show"})

    async def run():
        async with TmdbClient(token="", db_path=db, poster_dir=str(tmp_path)) as c:
            c._client = httpx.AsyncClient(transport=httpx.MockTransport(answer),
                                          base_url="https://api.themoviedb.org/3")
            with pytest.raises(TmdbNotConfigured):
                await c.title_typed(9, "tv")
            assert sent == [] and "TMDB" not in caplog.text
            # Saving the key counts at once, also while it looked offline.
            c._offline_until = time.monotonic() + 60
            c.set_key("k")
            assert c._offline_until == 0.0
            assert (await c.title_typed(9, "tv", need_imdb=False))["name"] == "Show"
            await c._client.aclose()

    with caplog.at_level("WARNING"):
        asyncio.run(run())
    assert set(sent) == {"Bearer k"}
