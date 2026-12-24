"""POST /watch/status: the progress bar and checkmark for any card (v0.3.1).

Movies: how far you got, done when completed. Shows: watched / aired regular
episodes (specials and not-yet-aired episodes left out), done when caught up.
"""

import sqlite3

from fastapi.testclient import TestClient

from app.db import init_db
from app.main import app
from app.routers.library import aired_episode_count


def _show(seasons, last):
    return {
        "name": "Show",
        "seasons": [{"season_number": n, "episode_count": c} for n, c in seasons.items()],
        "last_episode_to_air": ({"season_number": last[0], "episode_number": last[1]}
                                if last else None),
    }


def _status(tmp_path, rows, details, titles):
    db_path = tmp_path / "st.db"
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    for tid, typ, s, e, pos, dur, comp in rows:
        conn.execute(
            "INSERT INTO watch_progress (title_id, type, season, episode, position_ms, "
            "duration_ms, completed) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (tid, typ, s, e, pos, dur, comp))
    conn.commit()
    conn.close()
    looked_up = []

    class MockTMDB:
        async def title_typed(self, tmdb_id, media_type, need_imdb=True):
            looked_up.append((tmdb_id, media_type))
            if tmdb_id not in details:
                raise RuntimeError("offline")
            return details[tmdb_id]

    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        app.state.tmdb_client = MockTMDB()
        r = client.post("/watch/status",
                        json={"titles": [{"id": i, "type": t} for i, t in titles]})
    assert r.status_code == 200
    return r.json()["status"], looked_up


def test_aired_count_skips_specials_and_unaired():
    assert aired_episode_count(_show({0: 3, 1: 10, 2: 12}, (2, 4))) == 14
    assert aired_episode_count(_show({1: 10}, None)) is None


def test_a_show_whose_numbers_run_on(tmp_path):
    """Hunter x Hunter's real numbers: S1 1-62, S2 63-136, S3 137-148."""
    hunter = _show({1: 62, 2: 74, 3: 12}, (3, 148))
    assert aired_episode_count(hunter) == 148
    rows = [(46298, "tv", 1 if e < 63 else 2 if e < 137 else 3, e, 1, 1, 1)
            for e in range(1, 149)]
    st, _ = _status(tmp_path, rows, {46298: hunter}, [(46298, "tv")])
    assert st["tv:46298"] == {"frac": 1.0, "done": True, "watched": 148, "aired": 148}
    # Season 3 marked before v0.5.0 (E1-12) and again since: 12, not 24.
    (tmp_path / "b").mkdir()
    rows = [(46298, "tv", 3, e, 1, 1, 1) for e in [*range(1, 13), *range(137, 149)]]
    st, _ = _status(tmp_path / "b", rows, {46298: hunter}, [(46298, "tv")])
    assert st["tv:46298"]["watched"] == 12


def test_movies(tmp_path):
    rows = [(1, "movie", None, None, 30, 120, 0),   # a quarter in
            (2, "movie", None, None, 0, 0, 1),      # completed
            (3, "movie", None, None, 0, 120, 0)]    # unmarked: no progress
    st, looked_up = _status(tmp_path, rows, {}, [(1, "movie"), (2, "movie"),
                                                 (3, "movie"), (4, "movie")])
    assert st["movie:1"] == {"frac": 0.25, "done": False}
    assert st["movie:2"] == {"frac": 1.0, "done": True}
    assert st["movie:3"] is None and st["movie:4"] is None
    assert looked_up == [], "movies never need TMDB"


def test_show_counts_aired_regular_episodes(tmp_path):
    rows = [(10, "tv", 1, e, 1, 1, 1) for e in range(1, 6)]       # S1E1-5 watched
    rows += [(10, "tv", 0, 1, 1, 1, 1),                            # a special
             (10, "tv", 1, 6, 600, 1200, 0)]                       # half of S1E6
    st, _ = _status(tmp_path, rows, {10: _show({0: 2, 1: 10}, (1, 10))}, [(10, "tv")])
    assert st["tv:10"] == {"frac": 0.55, "done": False, "watched": 5, "aired": 10}


def test_caught_up_show_is_done_until_a_new_episode_airs(tmp_path):
    rows = [(20, "tv", 1, e, 1, 1, 1) for e in range(1, 4)]
    st, _ = _status(tmp_path, rows, {20: _show({1: 8}, (1, 3))}, [(20, "tv")])
    assert st["tv:20"]["done"] is True and st["tv:20"]["frac"] == 1.0
    st, _ = _status(tmp_path, rows, {20: _show({1: 8}, (1, 4))}, [(20, "tv")])
    assert st["tv:20"]["done"] is False and st["tv:20"]["frac"] == 0.75


def test_ids_are_typed_and_unknown_shows_are_skipped(tmp_path):
    # tv 79744 is The Rookie, movie 79744 another title: never mixed up.
    rows = [(79744, "tv", 1, 1, 1, 1, 1), (79744, "movie", None, None, 10, 100, 0),
            (99, "tv", 1, 1, 1, 1, 1)]
    st, looked_up = _status(tmp_path, rows, {79744: _show({1: 4}, (1, 4))},
                            [(79744, "tv"), (79744, "movie"), (99, "tv"), (5, "tv")])
    assert st["tv:79744"]["watched"] == 1 and st["tv:79744"]["aired"] == 4
    assert st["movie:79744"] == {"frac": 0.1, "done": False}
    assert st["tv:99"] is None, "TMDB unreachable: no bar rather than a wrong one"
    assert st["tv:5"] is None
    assert sorted(looked_up) == [(99, "tv"), (79744, "tv")], "only shows with watch rows"


def test_too_many_titles_is_refused():
    with TestClient(app) as client:
        r = client.post("/watch/status",
                        json={"titles": [{"id": i, "type": "movie"} for i in range(201)]})
    assert r.status_code == 400
