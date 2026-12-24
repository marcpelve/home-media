"""Offline library: /library, /library/file, upsert_title, local_poster_path.

These exercise the DB-direct code path (no TMDB / network), so the library
works with no internet.
"""

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app import library as lib
from app import watch
from app.db import init_db
from app.main import app


def _seed(tmp_path: Path):
    """Create a fixture DB with a TV show (2 eps) and a movie, plus local files."""
    db_path = tmp_path / "test.db"
    init_db(db_path)

    media = tmp_path / "downloads" / "Test.Show.S01E01.mkv"
    media.parent.mkdir(parents=True, exist_ok=True)
    media.write_bytes(b"fake video bytes")
    movie = tmp_path / "downloads" / "Great.Movie.2019.mkv"
    movie.write_bytes(b"fake movie bytes")

    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO titles (tmdb_id, type, title, year, poster_path) "
        "VALUES (123, 'tv', 'Test Show', 2020, '/p/test.jpg')"
    )
    conn.execute(
        "INSERT INTO titles (tmdb_id, type, title, year, poster_path) "
        "VALUES (456, 'movie', 'Great Movie', 2019, '/p/movie.jpg')"
    )
    conn.execute(
        "INSERT INTO downloads (title_id, episode, hash, file_path, status) "
        "VALUES (123, 1, 'h1', ?, 'done')",
        (str(media),),
    )
    conn.execute(
        "INSERT INTO downloads (title_id, episode, hash, file_path, status) "
        "VALUES (456, NULL, 'h2', ?, 'done')",
        (str(movie),),
    )
    conn.execute(
        "INSERT INTO watch_progress (title_id, season, episode, position_ms, "
        "duration_ms, completed) VALUES (123, 1, 1, 5000, 60000, 0)"
    )
    conn.commit()
    conn.close()
    # Rows above are untyped, like a pre-migration DB: re-running init_db
    # (what startup does) types them.
    init_db(db_path)
    return db_path, media, movie


def test_library_lists_local_files(tmp_path):
    db_path, media, movie = _seed(tmp_path)
    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        resp = client.get("/library")
        assert resp.status_code == 200
        titles = {t["tmdb_id"]: t for t in resp.json()["titles"]}
        assert set(titles) == {123, 456}

        tv = titles[123]
        assert tv["title"] == "Test Show"
        assert tv["type"] == "tv"
        assert len(tv["episodes"]) == 1
        assert tv["episodes"][0]["file_path"] == str(media)
        assert tv["episodes"][0]["position_ms"] == 5000
        assert tv["episodes"][0]["completed"] is False
        assert tv["poster"] == "/tmdb/poster/123?size=w342&type=tv"

        mov = titles[456]
        assert mov["title"] == "Great Movie"
        assert mov["type"] == "movie"
        assert mov["episodes"][0]["file_path"] == str(movie)


def test_library_file_resolves_path(tmp_path):
    db_path, media, movie = _seed(tmp_path)
    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        r = client.get("/library/file", params={"tmdb_id": 123, "episode": 1})
        assert r.status_code == 200
        assert r.json()["file_path"] == str(media)

        r = client.get("/library/file", params={"tmdb_id": 456})
        assert r.status_code == 200
        assert r.json()["file_path"] == str(movie)

        r = client.get("/library/file", params={"tmdb_id": 999, "episode": 1})
        assert r.status_code == 404


def test_watch_progress_current_episode(tmp_path):
    db_path, _, _ = _seed(tmp_path)
    with TestClient(app) as client:
        app.state.db_path = str(db_path)

        # TV show with a progress row -> returns the current episode.
        r = client.get("/watch/progress/123")
        assert r.status_code == 200
        body = r.json()
        assert body["season"] == 1
        assert body["episode"] == 1
        assert body["position_ms"] == 5000
        assert body["completed"] is False

        # Movie has no episode progress -> empty object.
        assert client.get("/watch/progress/456").json() == {}

        # Unknown title -> empty object.
        assert client.get("/watch/progress/999").json() == {}


def test_upsert_title_and_local_poster(tmp_path):
    db_path, _, _ = _seed(tmp_path)
    data = {
        "_type": "movie",
        "title": "New Movie",
        "release_date": "2018-05-01",
        "poster_path": "/p/new.jpg",
    }
    id1 = lib.upsert_title(str(db_path), 789, data)
    id2 = lib.upsert_title(str(db_path), 789, data)
    assert id1 == id2  # idempotent
    assert lib.local_poster_path(str(db_path), 789) == "/p/new.jpg"

    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        by_id = {t["tmdb_id"]: t for t in client.get("/library").json()["titles"]}
        # 789 has metadata but no local file, so it must NOT appear in the
        # library (a viewed-but-not-downloaded title is not part of it).
        assert 789 not in by_id
        # The seeded titles (which have local files) still appear.
        assert 123 in by_id and 456 in by_id


def test_watch_progress_specific_episode(tmp_path):
    db_path, _, _ = _seed(tmp_path)
    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        # exact episode -> that row
        body = client.get(
            "/watch/progress/123", params={"season": 1, "episode": 1}
        ).json()
        assert body["season"] == 1 and body["episode"] == 1
        assert body["position_ms"] == 5000
        # a missing episode -> empty object
        assert client.get(
            "/watch/progress/123", params={"season": 1, "episode": 2}
        ).json() == {}
        # season without episode -> falls back to current-episode (S01E01)
        body = client.get("/watch/progress/123", params={"season": 1}).json()
        assert body["episode"] == 1


def test_upsert_progress_completed_is_sticky(tmp_path):
    db_path, _, _ = _seed(tmp_path)
    # Crossing the threshold marks it complete.
    watch.upsert_progress(
        str(db_path), 456, position_ms=54000, duration_ms=60000, completed=True
    )
    # A later save below the threshold (seek-back) must not un-complete it.
    watch.upsert_progress(
        str(db_path), 456, position_ms=5000, duration_ms=60000, completed=False
    )
    row = watch.get_progress(str(db_path), 456)
    assert row is not None
    assert row["completed"] == 1
    assert row["position_ms"] == 5000  # position updated, completed preserved


def test_watch_complete_movie(tmp_path):
    db_path, _, _ = _seed(tmp_path)
    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        r = client.post("/watch/complete", json={"title_id": 456})
        assert r.status_code == 200
        assert r.json()["completed"] == 1
        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT completed FROM watch_progress "
            "WHERE title_id = 456 AND season IS NULL AND episode IS NULL"
        ).fetchone()
        conn.close()
        assert row is not None and row[0] == 1


def test_watch_complete_episode_preserves_position(tmp_path):
    db_path, _, _ = _seed(tmp_path)
    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        r = client.post(
            "/watch/complete", json={"title_id": 123, "season": 1, "episode": 1}
        )
        assert r.status_code == 200
        body = client.get(
            "/watch/progress/123", params={"season": 1, "episode": 1}
        ).json()
        assert body["completed"] is True
        assert body["position_ms"] == 5000  # saved position preserved


def test_watch_complete_whole_season(tmp_path):
    db_path, _, _ = _seed(tmp_path)
    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        r = client.post(
            "/watch/complete",
            json={
                "title_id": 123,
                "season": 1,
                "whole_season": True,
                "episode_count": 3,
            },
        )
        assert r.status_code == 200
        assert r.json()["completed"] == 3
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT episode, completed, position_ms FROM watch_progress "
            "WHERE title_id = 123 AND season = 1 ORDER BY episode"
        ).fetchall()
        conn.close()
        assert [r[0] for r in rows] == [1, 2, 3]
        assert all(r[1] == 1 for r in rows)
        # ep 1 kept its saved position; eps 2-3 are fresh 0/0 rows
        assert rows[0][2] == 5000
        assert rows[1][2] == 0 and rows[2][2] == 0


def test_watch_complete_whole_season_when_numbers_run_on(tmp_path):
    """The season's own numbers, from the TMDB details cached when the show
    was opened (Naruto season 3: E105-158)."""
    db = _mark_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO tmdb_cache (path, payload, created_at, ttl_seconds) "
                 "VALUES ('tv/46260', ?, 0, 1)", (json.dumps(NARUTO),))
    conn.commit()
    conn.close()
    with TestClient(app) as client:
        app.state.db_path = str(db)
        r = client.post("/watch/complete", json={"title_id": 46260, "type": "tv", "season": 3,
                                                 "whole_season": True, "episode_count": 54})
        assert r.json() == {"completed": 54}
        assert client.get("/watch/progress/46260/watched").json() == {"3": list(range(105, 159))}


def test_delete_library_title(tmp_path):
    from app.downloads import DownloadManager

    db_path, media, movie = _seed(tmp_path)
    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        app.state.downloads = DownloadManager(db_path, dest_dir=tmp_path / "downloads")
        r = client.delete("/library/123")
        assert r.status_code == 200
        assert r.json()["removed"] == 1
        by_id = {t["tmdb_id"] for t in client.get("/library").json()["titles"]}
        assert by_id == {456}, "the TV show is gone; the movie remains"
        assert not media.exists(), "the downloaded file is deleted"
        assert movie.exists(), "the untouched file is kept"


def test_delete_library_episode(tmp_path):
    from app.downloads import DownloadManager

    db_path, media, movie = _seed(tmp_path)
    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        app.state.downloads = DownloadManager(db_path, dest_dir=tmp_path / "downloads")
        r = client.delete("/library/123/episodes/1")
        assert r.status_code == 200
        assert r.json()["removed"] == 1
        # 123 had a single episode, so removing it drops the whole title.
        by_id = {t["tmdb_id"] for t in client.get("/library").json()["titles"]}
        assert by_id == {456}
        assert not media.exists()
        assert movie.exists()


def test_watch_list_groups_by_show(tmp_path):
    """Continue Watching: one card per show; resume = first unwatched episode;
    fully-watched titles drop out."""
    db_path = tmp_path / "cw.db"
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    # Show 1: two episodes in progress -> one card at S01E01 (the first).
    conn.execute("INSERT INTO watch_progress (title_id, season, episode, position_ms, duration_ms, completed) VALUES (1, 1, 1, 5000, 60000, 0)")
    conn.execute("INSERT INTO watch_progress (title_id, season, episode, position_ms, duration_ms, completed) VALUES (1, 1, 2, 10000, 60000, 0)")
    # Show 2: all episodes complete -> excluded.
    conn.execute("INSERT INTO watch_progress (title_id, season, episode, position_ms, duration_ms, completed) VALUES (2, 1, 1, 60000, 60000, 1)")
    conn.execute("INSERT INTO watch_progress (title_id, season, episode, position_ms, duration_ms, completed) VALUES (2, 1, 2, 60000, 60000, 1)")
    # Show 3: E1 complete, E2 in progress -> one card at S01E02.
    conn.execute("INSERT INTO watch_progress (title_id, season, episode, position_ms, duration_ms, completed) VALUES (3, 1, 1, 60000, 60000, 1)")
    conn.execute("INSERT INTO watch_progress (title_id, season, episode, position_ms, duration_ms, completed) VALUES (3, 1, 2, 7000, 60000, 0)")
    # Movie 4: in progress -> one card.
    conn.execute("INSERT INTO watch_progress (title_id, season, episode, position_ms, duration_ms, completed) VALUES (4, NULL, NULL, 12000, 90000, 0)")
    # Movie 5: complete -> excluded.
    conn.execute("INSERT INTO watch_progress (title_id, season, episode, position_ms, duration_ms, completed) VALUES (5, NULL, NULL, 90000, 90000, 1)")
    conn.commit()
    conn.close()
    init_db(db_path)  # types the rows, as startup would

    class MockTMDB:
        async def title(self, tmdb_id):
            return {"title": f"Title {tmdb_id}", "_type": "movie" if tmdb_id >= 4 else "tv"}

        async def title_typed(self, tmdb_id, media_type, need_imdb=True):
            return {"title": f"Title {tmdb_id}", "_type": media_type}

    with TestClient(app) as client:
        # Set state inside the context: the app lifespan (entered here) resets
        # db_path and tmdb_client, so this must run after it.
        app.state.db_path = str(db_path)
        app.state.tmdb_client = MockTMDB()
        items = client.get("/watch").json()["items"]
    by_id = {it["title_id"]: it for it in items}
    # Only the not-finished titles appear.
    assert set(by_id) == {1, 3, 4}
    # Show 1 -> one card, resume at the first (lowest) unwatched episode S01E01.
    assert by_id[1]["season"] == 1 and by_id[1]["episode"] == 1
    # Show 3 -> resume at S01E02 (E1 is already complete).
    assert by_id[3]["season"] == 1 and by_id[3]["episode"] == 2
    # Movie 4 -> its saved position is carried through.
    assert by_id[4]["position_ms"] == 12000


# ---------------------------------------------------------------------------
# Continue Watching: next episode after the furthest completed one
# ---------------------------------------------------------------------------

from app.routers.library import next_aired_episode  # noqa: E402


def _show(seasons, last):
    """A TMDB tv details payload: seasons = {number: episode_count}."""
    return {
        "name": "Show",
        "seasons": [{"season_number": n, "episode_count": c} for n, c in seasons.items()],
        "last_episode_to_air": (
            {"season_number": last[0], "episode_number": last[1]} if last else None
        ),
    }


def test_next_aired_same_season():
    assert next_aired_episode(_show({1: 10, 8: 18}, (8, 18)), 8, 9) == (8, 10)


def test_next_aired_rolls_into_next_season_skipping_specials():
    d = _show({0: 3, 1: 10, 2: 0, 3: 8}, (3, 8))
    assert next_aired_episode(d, 1, 10) == (3, 1)


def test_next_aired_none_when_series_finished():
    assert next_aired_episode(_show({1: 10, 7: 13}, (7, 13)), 7, 13) is None


def test_next_aired_none_when_next_not_out_yet():
    # Season 9 is announced with 20 episodes but only 3 have aired.
    d = _show({8: 18, 9: 20}, (9, 3))
    assert next_aired_episode(d, 9, 3) is None
    assert next_aired_episode(d, 9, 2) == (9, 3)
    assert next_aired_episode(d, 8, 18) == (9, 1)


def test_next_aired_none_without_last_aired_or_seasons():
    assert next_aired_episode(_show({1: 10}, None), 1, 1) is None
    assert next_aired_episode({"last_episode_to_air": {"season_number": 1,
                                                       "episode_number": 5}}, 1, 1) is None


# Real numbers (the owner's anime survey): TMDB runs them on from season to
# season (seasons.season_starts).
NARUTO = _show({0: 5, 1: 52, 2: 52, 3: 54, 4: 62}, (4, 220))
HUNTER = _show({1: 62, 2: 74, 3: 12}, (3, 148))


def test_next_aired_when_numbers_run_on():
    assert next_aired_episode(NARUTO, 1, 52) == (2, 53)
    assert next_aired_episode(NARUTO, 2, 53) == (2, 54)
    assert next_aired_episode(NARUTO, 2, 104) == (3, 105)
    assert next_aired_episode(NARUTO, 4, 219) == (4, 220)
    assert next_aired_episode(NARUTO, 4, 220) is None
    assert next_aired_episode(HUNTER, 2, 136) == (3, 137)
    assert next_aired_episode(HUNTER, 3, 148) is None
    # A row from before v0.5.0 ("S3E1") counts from the season's start.
    assert next_aired_episode(NARUTO, 3, 1) == (3, 106)
    assert next_aired_episode(NARUTO, 3, 54) == (4, 159)


def test_next_aired_every_step_of_a_show_that_runs_on():
    at, seen = (1, 1), [(1, 1)]
    while (at := next_aired_episode(NARUTO, *at)) is not None:
        seen.append(at)
    assert [e for _, e in seen] == list(range(1, 221))


def _watch_items(tmp_path, rows, details):
    db_path = tmp_path / "nu.db"
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    for i, (tid, typ, s, e, pos, dur, comp) in enumerate(rows):
        conn.execute(
            "INSERT INTO watch_progress (title_id, type, season, episode, position_ms, "
            "duration_ms, completed, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (tid, typ, s, e, pos, dur, comp, f"2026-12-0{1 + i % 9} 12:00:00"),
        )
    conn.commit()
    conn.close()

    class MockTMDB:
        async def title_typed(self, tmdb_id, media_type, need_imdb=True):
            if tmdb_id not in details:
                raise RuntimeError("offline")
            return dict(details[tmdb_id], _type=media_type)

    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        app.state.tmdb_client = MockTMDB()
        items = client.get("/watch").json()["items"]
    return {it["title_id"]: it for it in items}


def test_watch_list_next_up_after_completed_episode(tmp_path):
    rookie = _show({1: 20, 8: 18}, (8, 18))
    by_id = _watch_items(tmp_path, [(79744, "tv", 8, 9, 2460, 2488, 1)], {79744: rookie})
    card = by_id[79744]
    assert (card["season"], card["episode"]) == (8, 10)
    assert card["position_ms"] == 0 and card["completed"] is False
    assert card["title"] == "Show"


def test_watch_list_next_up_when_numbers_run_on(tmp_path):
    by_id = _watch_items(tmp_path, [(46260, "tv", 1, 52, 1, 1, 1), (46298, "tv", 2, 63, 1, 1, 1),
                                    (31910, "tv", 3, 71, 1, 1, 1)],
                         {46260: NARUTO, 46298: HUNTER,
                          31910: _show({1: 32, 2: 21, 3: 18}, (3, 71))})
    assert (by_id[46260]["season"], by_id[46260]["episode"]) == (2, 53)
    assert (by_id[46298]["season"], by_id[46298]["episode"]) == (2, 64)
    assert 31910 not in by_id, "caught up"


def test_watch_list_finished_and_caught_up_shows_drop_out(tmp_path):
    rows = [
        (5920, "tv", 7, 12, 1, 1, 1), (5920, "tv", 7, 13, 1, 1, 1),   # series over
        (1, "tv", 9, 3, 1, 1, 1),                                     # caught up, airing
    ]
    details = {5920: _show({7: 13}, (7, 13)), 1: _show({8: 18, 9: 20}, (9, 3))}
    assert _watch_items(tmp_path, rows, details) == {}


def test_watch_list_in_progress_after_furthest_completed_wins(tmp_path):
    rows = [
        (2, "tv", 8, 9, 1, 1, 1),
        (2, "tv", 8, 10, 7560, 2490304, 0),
        (2, "tv", 8, 11, 1400, 2452128, 0),
    ]
    card = _watch_items(tmp_path, rows, {2: _show({8: 18}, (8, 18))})[2]
    assert (card["season"], card["episode"]) == (8, 10)
    assert card["position_ms"] == 7560


def test_watch_list_ignores_abandoned_partial_before_furthest_completed(tmp_path):
    rows = [
        (3, "tv", 2, 3, 5000, 60000, 0),   # old, half-watched
        (3, "tv", 5, 4, 1, 1, 1),
    ]
    card = _watch_items(tmp_path, rows, {3: _show({2: 10, 5: 10}, (5, 10))})[3]
    assert (card["season"], card["episode"]) == (5, 5)


def test_watch_list_next_up_rolls_to_next_season(tmp_path):
    rows = [(4, "tv", 1, 10, 1, 1, 1)]
    card = _watch_items(tmp_path, rows, {4: _show({0: 2, 1: 10, 2: 8}, (2, 8))})[4]
    assert (card["season"], card["episode"]) == (2, 1)


def test_watch_list_specials_dont_set_the_furthest_point(tmp_path):
    # Only a special watched, plus a started S1E1: resume S1E1.
    rows = [(6, "tv", 0, 1, 1, 1, 1), (6, "tv", 1, 1, 3000, 60000, 0)]
    card = _watch_items(tmp_path, rows, {6: _show({1: 10}, (1, 10))})[6]
    assert (card["season"], card["episode"]) == (1, 1)
    # Only a special watched: nothing to resume.
    assert _watch_items(tmp_path / "b", [(7, "tv", 0, 1, 1, 1, 1)],
                        {7: _show({1: 10}, (1, 10))}) == {}


def test_watch_list_next_up_skipped_when_details_unavailable(tmp_path):
    assert _watch_items(tmp_path, [(8, "tv", 1, 1, 1, 1, 1)], {}) == {}


def test_watch_list_orders_by_when_watched_not_when_imported(tmp_path):
    """A Trakt import writes old plays with updated_at = import time; they
    must not jump ahead of what you watched this week."""
    db_path = tmp_path / "order.db"
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    rows = [
        # Imported today, watched in 2024.
        (10, 1, 3, 1, "2024-05-01T20:00:00.000Z", "2026-12-06 01:00:00"),
        # Finished locally on Dec 4.
        (11, 2, 4, 1, "2026-12-04 21:00:00", "2026-12-04 21:00:00"),
        # In progress, touched Dec 5.
        (12, 1, 1, 0, None, "2026-12-05 20:00:00"),
    ]
    for tid, s, e, comp, cat, upd in rows:
        conn.execute(
            "INSERT INTO watch_progress (title_id, type, season, episode, position_ms, "
            "duration_ms, completed, completed_at, updated_at) "
            "VALUES (?, 'tv', ?, ?, 1000, 60000, ?, ?, ?)",
            (tid, s, e, comp, cat, upd),
        )
    conn.commit()
    conn.close()

    class MockTMDB:
        async def title_typed(self, tmdb_id, media_type, need_imdb=True):
            return dict(_show({1: 10, 2: 10}, (2, 10)), _type=media_type)

    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        app.state.tmdb_client = MockTMDB()
        items = client.get("/watch").json()["items"]
    assert [it["title_id"] for it in items] == [12, 11, 10]


# ---------------------------------------------------------------------------
# Mark / unmark watched
# ---------------------------------------------------------------------------

def _mark_db(tmp_path):
    db_path = tmp_path / "mark.db"
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO titles (tmdb_id, type, title) VALUES (79744, 'tv', 'The Rookie')")
    conn.execute("INSERT INTO titles (tmdb_id, type, title) VALUES (872585, 'movie', 'Oppenheimer')")
    conn.commit()
    conn.close()
    return db_path


def _rows(db_path, tid):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(
            "SELECT season, episode, completed, position_ms, completed_at IS NOT NULL "
            "FROM watch_progress WHERE title_id = ? ORDER BY season, episode", (tid,)
        ).fetchall()
    finally:
        conn.close()


def _client(db_path):
    tc = TestClient(app)
    tc.__enter__()
    app.state.db_path = str(db_path)
    return tc


def test_complete_episode_list_up_to_here(tmp_path):
    db = _mark_db(tmp_path)
    tc = _client(db)
    try:
        r = tc.post("/watch/complete", json={"title_id": 79744, "type": "tv",
                                             "season": 8, "episodes": [3, 1, 2, 2, 0]})
        assert r.json() == {"completed": 3}
        assert tc.get("/watch/progress/79744/watched").json() == {"8": [1, 2, 3]}
    finally:
        tc.__exit__(None, None, None)
    assert [(s, e, c) for s, e, c, _, _ in _rows(db, 79744)] == [
        (8, 1, 1), (8, 2, 1), (8, 3, 1)]


def test_uncomplete_episode_clears_watched_and_position(tmp_path):
    db = _mark_db(tmp_path)
    watch.upsert_progress(db, 79744, 600000, 2400000, season=8, episode=9, media_type="tv")
    watch.upsert_complete(db, 79744, 8, 9, "tv")
    conn = sqlite3.connect(db)
    conn.execute("UPDATE watch_progress SET updated_at = '2020-01-01 00:00:00'")
    conn.commit()
    conn.close()
    tc = _client(db)
    try:
        r = tc.post("/watch/uncomplete", json={"title_id": 79744, "type": "tv",
                                               "season": 8, "episode": 9})
        assert r.json() == {"uncompleted": 1}
        # Nothing to unmark: no row for E10.
        r = tc.post("/watch/uncomplete", json={"title_id": 79744, "type": "tv",
                                               "season": 8, "episode": 10})
        assert r.json() == {"uncompleted": 0}
        assert tc.get("/watch/progress/79744/watched").json() == {}
    finally:
        tc.__exit__(None, None, None)
    assert _rows(db, 79744) == [(8, 9, 0, 0, 0)]
    conn = sqlite3.connect(db)
    upd = conn.execute("SELECT updated_at FROM watch_progress").fetchone()[0]
    conn.close()
    assert upd > "2020-01-01 00:00:00"  # newer, so it wins in cloud sync


def test_uncomplete_whole_season_and_show(tmp_path):
    db = _mark_db(tmp_path)
    for s, e in [(1, 1), (1, 2), (2, 1), (2, 2)]:
        watch.upsert_complete(db, 79744, s, e, "tv")
    tc = _client(db)
    try:
        r = tc.post("/watch/uncomplete", json={"title_id": 79744, "type": "tv",
                                               "season": 1, "whole_season": True})
        assert r.json() == {"uncompleted": 2}
        assert tc.get("/watch/progress/79744/watched").json() == {"2": [1, 2]}
        r = tc.post("/watch/uncomplete", json={"title_id": 79744, "type": "tv",
                                               "whole_show": True})
        assert r.json() == {"uncompleted": 4}
        assert tc.get("/watch/progress/79744/watched").json() == {}
    finally:
        tc.__exit__(None, None, None)


def test_uncomplete_movie(tmp_path):
    db = _mark_db(tmp_path)
    watch.upsert_complete(db, 872585, None, None, "movie")
    tc = _client(db)
    try:
        r = tc.post("/watch/uncomplete", json={"title_id": 872585, "type": "movie"})
        assert r.json() == {"uncompleted": 1}
    finally:
        tc.__exit__(None, None, None)
    assert _rows(db, 872585) == [(None, None, 0, 0, 0)]


def test_unmarked_rows_dont_hold_a_show_in_continue_watching(tmp_path):
    """Unmarking everything leaves rows (for sync) that are neither watched
    nor started; Continue Watching must ignore them."""
    by_id = _watch_items(tmp_path, [
        (20, "tv", 1, 1, 0, 0, 0),
        (20, "tv", 1, 2, 0, 0, 0),
        (21, "movie", None, None, 0, 0, 0),
    ], {20: _show({1: 10}, (1, 10)), 21: {"title": "M"}})
    assert by_id == {}


def test_remark_keeps_original_watch_date(tmp_path):
    db = _mark_db(tmp_path)
    watch.upsert_complete(db, 79744, 8, 9, "tv")
    conn = sqlite3.connect(db)
    conn.execute("UPDATE watch_progress SET completed_at = '2026-03-14T02:10:00.000Z'")
    conn.commit()
    conn.close()
    watch.upsert_complete(db, 79744, 8, 9, "tv")
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT completed_at FROM watch_progress").fetchone()[0] \
        == "2026-03-14T02:10:00.000Z"
    conn.close()


def test_hide_removes_from_continue_watching_until_watched_again(tmp_path):
    db_path = tmp_path / "hide.db"
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO watch_progress (title_id, type, season, episode, position_ms, "
        "duration_ms, completed, updated_at) VALUES (30, 'tv', 1, 2, 5000, 60000, 0, "
        "'2026-12-01 10:00:00')"
    )
    conn.execute(
        "INSERT INTO watch_progress (title_id, type, position_ms, duration_ms, completed, "
        "updated_at) VALUES (31, 'movie', 5000, 60000, 0, '2026-12-01 10:00:00')"
    )
    conn.commit()
    conn.close()

    class MockTMDB:
        async def title_typed(self, tmdb_id, media_type, need_imdb=True):
            return dict(_show({1: 10}, (1, 10)), _type=media_type)

    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        app.state.tmdb_client = MockTMDB()
        assert {it["title_id"] for it in client.get("/watch").json()["items"]} == {30, 31}
        assert client.post("/watch/hide", json={"title_id": 30, "type": "tv"}).json() \
            == {"hidden": True}
        assert client.post("/watch/hide", json={"title_id": 30, "type": "x"}).status_code == 400
        assert {it["title_id"] for it in client.get("/watch").json()["items"]} == {31}
        # Watching it again brings it back.
        watch.upsert_progress(str(db_path), 30, 9000, 60000, season=1, episode=2,
                              media_type="tv")
        assert {it["title_id"] for it in client.get("/watch").json()["items"]} == {30, 31}
