"""GET /tmdb/recommendations (v0.4.3): Home's "Recommended for You" and
"Because You Watched" rows, from TMDB's recommendations for the titles
watched here (app/recommendations.py).

TMDB results below have the list-result shape captured from the dev PC's
tmdb_cache (discover rows, 2026-12-10: adult, backdrop_path, genre_ids, id,
origin_country, original_language, original_name/title, overview,
popularity, poster_path, first_air_date/release_date, name/title,
vote_average, vote_count), plus media_type as TMDB's recommendations add it.
Titles and ids are real TMDB ones.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import init_db
from app.routers.tmdb import router as tmdb_router
from app.tmdb import TTL_RECOMMENDATIONS, TmdbClient


def _tv(tmdb_id, name, genres, lang="en", country="US", popularity=50.0):
    return {"adult": False, "backdrop_path": f"/b{tmdb_id}.jpg", "genre_ids": genres,
            "id": tmdb_id, "origin_country": [country], "original_language": lang,
            "original_name": name, "overview": "", "popularity": popularity,
            "poster_path": f"/p{tmdb_id}.jpg", "first_air_date": "2020-01-01",
            "name": name, "vote_average": 8.0, "vote_count": 1000, "media_type": "tv"}


def _movie(tmdb_id, title, genres, lang="en", popularity=50.0):
    return {"adult": False, "backdrop_path": f"/b{tmdb_id}.jpg", "genre_ids": genres,
            "id": tmdb_id, "original_language": lang, "original_title": title,
            "overview": "", "popularity": popularity, "poster_path": f"/p{tmdb_id}.jpg",
            "release_date": "2020-01-01", "title": title, "video": False,
            "vote_average": 8.0, "vote_count": 1000, "media_type": "movie"}


BETTER_CALL_SAUL = _tv(60059, "Better Call Saul", [80, 18])
OZARK = _tv(69740, "Ozark", [80, 18])
NARCOS = _tv(63351, "Narcos", [80, 18])
SEVERANCE = _tv(95396, "Severance", [18, 9648, 10765])
NINE_ONE_ONE = _tv(75219, "9-1-1", [18, 80])
CHICAGO_PD = _tv(58841, "Chicago P.D.", [80, 18])
DEMON_SLAYER = _tv(85937, "Demon Slayer: Kimetsu no Yaiba", [16, 10759, 10765],
                   lang="ja", country="JP")
WEATHERING = _movie(568160, "Weathering with You", [16, 10749, 14], lang="ja")
SPIRITED_AWAY = _movie(129, "Spirited Away", [16, 10751, 14], lang="ja")
SUZUME = _movie(916224, "Suzume", [16, 12, 14], lang="ja")
A_SILENT_VOICE = _movie(378064, "A Silent Voice: The Movie", [16, 18, 10749], lang="ja")
BREAKING_BAD_TV = _tv(1396, "Breaking Bad", [18, 80])

# Seeds' recommendations. Better Call Saul is recommended by two seeds, so
# it leads "Recommended for You".
RECS = {
    "/tv/1396/recommendations": [BETTER_CALL_SAUL, OZARK, NARCOS, SEVERANCE],
    "/tv/79744/recommendations": [NINE_ONE_ONE, CHICAGO_PD, BETTER_CALL_SAUL],
    "/movie/372058/recommendations": [WEATHERING, SPIRITED_AWAY, SUZUME,
                                      A_SILENT_VOICE, DEMON_SLAYER, BREAKING_BAD_TV],
}


def _details(tmdb_id, name, genres, lang="en", country="US", movie=False):
    """A TMDB details payload (genres as objects), trimmed to what's read."""
    d = {"id": tmdb_id, "genres": [{"id": g, "name": ""} for g in genres],
         "original_language": lang, "origin_country": [country]}
    d["title" if movie else "name"] = name
    return d


SEED_DETAILS = {
    "tv/1396": _details(1396, "Breaking Bad", [18, 80]),
    "tv/79744": _details(79744, "The Rookie", [80, 18, 35]),
    "movie/372058": _details(372058, "Your Name.", [16, 10749, 18], lang="ja",
                             country="JP", movie=True),
}


def _db(tmp_path: Path) -> str:
    db_path = str(tmp_path / "recs.db")
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.executemany("INSERT INTO titles (tmdb_id, type, title) VALUES (?, ?, ?)", [
        (1396, "tv", "Breaking Bad"),
        (79744, "tv", "The Rookie"),
        (372058, "movie", "Your Name."),
        (95396, "tv", "Severance"),
    ])
    rows = [
        # Breaking Bad: a Trakt import, finished long ago; updated_at is the
        # import time and must not make it the latest.
        (1396, "tv", 1, 1, 2700000, 2700000, 1, "2026-12-01 20:00:00", "2026-12-10 09:00:00"),
        # The Rookie: an episode in progress, watched on 12-05.
        (79744, "tv", 6, 3, 1200000, 2600000, 0, None, "2026-12-05 21:00:00"),
        # Your Name.: finished on 12-08, the most recent watch.
        (372058, "movie", None, None, 6400000, 6400000, 1, "2026-12-08 22:00:00", "2026-12-08 22:00:00"),
        # Severance: unmarked (no progress, not completed). Not a seed, but
        # you have touched it, so it isn't recommended either.
        (95396, "tv", 1, 1, 0, 0, 0, None, "2026-12-09 10:00:00"),
    ]
    conn.executemany(
        "INSERT INTO watch_progress (title_id, type, season, episode, position_ms, "
        "duration_ms, completed, completed_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)", rows)
    # The seeds' TMDB details, cached as Continue Watching leaves them: Your
    # Name. is anime, the two shows aren't.
    for path, details in SEED_DETAILS.items():
        conn.execute("INSERT INTO tmdb_cache (path, payload, created_at, ttl_seconds) "
                     "VALUES (?, ?, 0, 604800)", (path, json.dumps(details)))
    # Narcos was removed from Continue Watching (hidden): never recommended.
    conn.execute("INSERT INTO continue_hidden (title_id, type, hidden_at) "
                 "VALUES (63351, 'tv', '2026-12-02 10:00:00')")
    conn.commit()
    conn.close()
    return db_path


def _app(db_path: str, recs: dict, calls: list, fail: set[str] = frozenset(),
         details: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        path = str(request.url.path).removeprefix("/3")
        calls.append(path)
        if path in fail:
            return httpx.Response(503, json={"status_message": "Service unavailable"})
        if details and path in details:
            return httpx.Response(200, json=details[path])
        if path in recs:
            return httpx.Response(200, json={"page": 1, "results": recs[path],
                                             "total_pages": 1, "total_results": len(recs[path])})
        return httpx.Response(404, json={"status_message": "Not found"})

    http = httpx.AsyncClient(base_url="https://api.themoviedb.org/3",
                             transport=httpx.MockTransport(handler))
    app = FastAPI()
    app.state.db_path = db_path
    app.state.tmdb_client = TmdbClient(token="t", db_path=db_path, client=http)
    app.include_router(tmdb_router)
    return app


def _ids(items):
    return [(it["id"], it["media_type"]) for it in items]


def test_rows_from_watch_history(tmp_path: Path):
    db_path = _db(tmp_path)
    calls: list[str] = []
    with TestClient(_app(db_path, RECS, calls)) as tc:
        resp = tc.get("/tmdb/recommendations")
    assert resp.status_code == 200
    data = resp.json()

    # The most recent watch is Your Name. (completed_at 12-08), not
    # Breaking Bad (whose updated_at is the 12-10 import stamp).
    assert data["because"]["all"]["seed"] == {"id": 372058, "type": "movie",
                                              "title": "Your Name."}

    for_you = _ids(data["for_you"]["all"])
    # Recommended by two seeds: first.
    assert for_you[0] == (60059, "tv")
    # Watched (Breaking Bad, Severance) or hidden (Narcos): left out.
    for skipped in [(1396, "tv"), (95396, "tv"), (63351, "tv")]:
        assert skipped not in for_you
    assert len(for_you) == len(set(for_you))

    # "Because You Watched" holds Your Name.'s picks; none of them repeats a
    # "Recommended for You" card unless that would leave under 4. Here all
    # of them are already in "Recommended for You", so the row keeps them.
    because = _ids(data["because"]["all"]["items"])
    assert because == [(568160, "movie"), (129, "movie"), (916224, "movie"),
                       (378064, "movie"), (85937, "tv")]
    # The anime pick keeps what the frontend needs to tag it.
    ds = data["because"]["all"]["items"][-1]
    assert ds["genre_ids"][0] == 16 and ds["original_language"] == "ja"

    # One request per seed; the unmarked title isn't a seed.
    assert sorted(calls) == sorted(RECS)


def test_because_row_skips_what_for_you_shows(tmp_path: Path):
    """With enough of its own picks, the last row repeats nothing above it."""
    db_path = _db(tmp_path)
    recs = dict(RECS)
    # Only Your Name. recommends these, so they're near the end of "For You"
    # with a 20-item cap of 30 candidates: some are left for the last row.
    extra = [_movie(10000 + i, f"Film {i}", [18]) for i in range(30)]
    recs["/tv/1396/recommendations"] = extra[:15] + RECS["/tv/1396/recommendations"]
    recs["/tv/79744/recommendations"] = extra[15:] + RECS["/tv/79744/recommendations"]
    recs["/movie/372058/recommendations"] = RECS["/movie/372058/recommendations"] + [
        _movie(20000 + i, f"Anime film {i}", [16], lang="ja") for i in range(6)]
    calls: list[str] = []
    with TestClient(_app(db_path, recs, calls)) as tc:
        data = tc.get("/tmdb/recommendations").json()
    for_you = set(_ids(data["for_you"]["all"]))
    because = _ids(data["because"]["all"]["items"])
    assert len(data["for_you"]["all"]) == 20
    assert len(because) >= 4
    assert not (set(because) & for_you)


def test_one_failed_seed_drops_only_its_picks(tmp_path: Path):
    db_path = _db(tmp_path)
    calls: list[str] = []
    with TestClient(_app(db_path, RECS, calls, fail={"/tv/79744/recommendations"})) as tc:
        resp = tc.get("/tmdb/recommendations")
    assert resp.status_code == 200
    for_you = _ids(resp.json()["for_you"]["all"])
    assert (75219, "tv") not in for_you  # The Rookie's pick
    assert (69740, "tv") in for_you       # Breaking Bad's still there


def test_recommendations_are_cached_for_a_day(tmp_path: Path):
    db_path = _db(tmp_path)
    calls: list[str] = []
    with TestClient(_app(db_path, RECS, calls)) as tc:
        tc.get("/tmdb/recommendations")
        first = len(calls)
        tc.get("/tmdb/recommendations")
    assert first == 3 and len(calls) == 3
    conn = sqlite3.connect(db_path)
    ttls = {r[0]: r[1] for r in conn.execute(
        "SELECT path, ttl_seconds FROM tmdb_cache WHERE path LIKE '%recommendations'")}
    conn.close()
    assert ttls == {"tv/1396/recommendations": TTL_RECOMMENDATIONS,
                    "tv/79744/recommendations": TTL_RECOMMENDATIONS,
                    "movie/372058/recommendations": TTL_RECOMMENDATIONS}
    assert TTL_RECOMMENDATIONS == 86_400


def test_one_title_watched_gives_only_the_because_row(tmp_path: Path):
    db_path = str(tmp_path / "one.db")
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO titles (tmdb_id, type, title) VALUES (372058, 'movie', 'Your Name.')")
    conn.execute("INSERT INTO watch_progress (title_id, type, position_ms, duration_ms, "
                 "completed, completed_at, updated_at) VALUES "
                 "(372058, 'movie', 600000, 6400000, 0, NULL, '2026-12-08 22:00:00')")
    conn.commit()
    conn.close()
    with TestClient(_app(db_path, RECS, [])) as tc:
        data = tc.get("/tmdb/recommendations").json()
    assert data["for_you"] == {}
    assert data["because"]["all"]["seed"]["title"] == "Your Name."
    assert len(data["because"]["all"]["items"]) == 6


def test_nothing_watched_gives_no_rows(tmp_path: Path):
    db_path = str(tmp_path / "none.db")
    init_db(db_path)
    calls: list[str] = []
    with TestClient(_app(db_path, RECS, calls)) as tc:
        assert tc.get("/tmdb/recommendations").json() == {"for_you": {}, "because": {}}
    assert calls == []


# ---------------------------------------------------------------------------
# One "Because You Watched" per tab (round 1 testing, 2026-12-19: an anime
# watched last left Movies and TV with no row at all)
# ---------------------------------------------------------------------------

def _seed_of(data, cat):
    b = data["because"].get(cat)
    return (b["seed"]["id"], b["seed"]["type"]) if b else None


def test_each_tab_gets_the_title_last_watched_in_it(tmp_path: Path):
    """Your Name. (anime) was watched last, then The Rookie, then Breaking
    Bad. TV's row comes from The Rookie, the Anime rows from Your Name."""
    db_path = _db(tmp_path)
    with TestClient(_app(db_path, RECS, [])) as tc:
        data = tc.get("/tmdb/recommendations").json()
    assert _seed_of(data, "all") == (372058, "movie")
    assert _seed_of(data, "anime") == (372058, "movie")
    assert _seed_of(data, "anime:movie") == (372058, "movie")
    assert _seed_of(data, "tv") == (79744, "tv")
    # No non-anime movie and no anime show watched: no row for those tabs.
    assert "movie" not in data["because"] and "anime:tv" not in data["because"]
    # Each row holds only what its tab shows. TV keeps Better Call Saul
    # (also in For You): without it fewer than 4 would be left.
    assert _ids(data["because"]["tv"]["items"]) == [
        (75219, "tv"), (58841, "tv"), (60059, "tv")]
    assert _ids(data["because"]["anime:movie"]["items"]) == [
        (568160, "movie"), (129, "movie"), (916224, "movie"), (378064, "movie")]
    assert (85937, "tv") in _ids(data["because"]["anime"]["items"])
    assert data["because"]["tv"]["seed"]["title"] == "The Rookie"


def test_an_older_title_seeds_its_tab_and_is_looked_up_once(tmp_path: Path):
    """A movie watched before the others, with no cached details: its
    details are fetched once, and Movies gets its row."""
    db_path = _db(tmp_path)
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO titles (tmdb_id, type, title) VALUES (27205, 'movie', '')")
    conn.execute("INSERT INTO watch_progress (title_id, type, position_ms, duration_ms, "
                 "completed, completed_at, updated_at) VALUES "
                 "(27205, 'movie', 6000000, 8880000, 1, '2026-11-01 20:00:00', "
                 "'2026-11-01 20:00:00')")
    conn.commit()
    conn.close()
    recs = dict(RECS)
    recs["/movie/27205/recommendations"] = [
        _movie(157336, "Interstellar", [12, 18, 878]),
        _movie(155, "The Dark Knight", [18, 28, 80]),
        _movie(1124, "The Prestige", [18, 9648, 878]),
        _movie(329865, "Arrival", [18, 878, 9648]),
        WEATHERING,  # anime: not for the Movies tab
    ]
    details = {"/movie/27205": _details(27205, "Inception", [28, 878, 12], movie=True)}
    calls: list[str] = []
    with TestClient(_app(db_path, recs, calls, details=details)) as tc:
        data = tc.get("/tmdb/recommendations").json()
    movie = data["because"]["movie"]
    assert movie["seed"] == {"id": 27205, "type": "movie", "title": "Inception"}
    assert _ids(movie["items"]) == [(157336, "movie"), (155, "movie"),
                                    (1124, "movie"), (329865, "movie")]
    assert calls.count("/movie/27205") == 1
    assert calls.count("/movie/27205/recommendations") == 1


def test_a_failed_details_lookup_counts_the_title_as_not_anime(tmp_path: Path):
    db_path = _db(tmp_path)
    conn = sqlite3.connect(db_path)
    conn.execute("DELETE FROM tmdb_cache WHERE path = 'tv/79744'")
    conn.commit()
    conn.close()
    with TestClient(_app(db_path, RECS, [], fail={"/tv/79744"})) as tc:
        resp = tc.get("/tmdb/recommendations")
    assert resp.status_code == 200
    assert _seed_of(resp.json(), "tv") == (79744, "tv")


# ---------------------------------------------------------------------------
# "Recommended for You" per tab (v0.4.4): with one list for all tabs, 18 of
# 20 picks were shows and Movies and Anime had one card each.
# ---------------------------------------------------------------------------

def _watch(db_path: str, titles, cached=True):
    """Finished titles, (id, type, name, genres, lang, day of November)."""
    conn = sqlite3.connect(db_path)
    for tmdb_id, mtype, name, genres, lang, day in titles:
        at = f"2026-11-{day:02d} 20:00:00"
        conn.execute("INSERT INTO titles (tmdb_id, type, title) VALUES (?, ?, ?)",
                     (tmdb_id, mtype, name))
        conn.execute("INSERT INTO watch_progress (title_id, type, season, episode, position_ms, "
                     "duration_ms, completed, completed_at, updated_at) VALUES "
                     "(?, ?, ?, ?, 100, 100, 1, ?, ?)",
                     (tmdb_id, mtype, *((1, 1) if mtype == "tv" else (None, None)), at, at))
        if cached:
            conn.execute("INSERT INTO tmdb_cache (path, payload, created_at, ttl_seconds) "
                         "VALUES (?, ?, 0, 604800)",
                         (f"{mtype}/{tmdb_id}", json.dumps(
                             _details(tmdb_id, name, genres, lang, movie=mtype == "movie"))))
    conn.commit()
    conn.close()


def test_for_you_is_made_from_each_tabs_own_titles(tmp_path: Path):
    """Twelve shows watched after two movies: the movies aren't among the
    last ten titles, and Movies still gets a row from them."""
    db_path = str(tmp_path / "tabs.db")
    init_db(db_path)
    _watch(db_path, [(100 + i, "tv", f"Show {i}", [18], "en", 10 + i) for i in range(12)])
    _watch(db_path, [(27205, "movie", "Inception", [28, 878], "en", 1),
                     (157336, "movie", "Interstellar", [12, 878], "en", 2)])
    recs = {f"/tv/{100 + i}/recommendations": [_tv(500 + i, f"Other show {i}", [18])]
            for i in range(12)}
    recs["/movie/27205/recommendations"] = [_movie(155, "The Dark Knight", [18, 28]),
                                            _movie(329865, "Arrival", [18, 878])]
    recs["/movie/157336/recommendations"] = [_movie(329865, "Arrival", [18, 878]), WEATHERING]
    calls: list[str] = []
    with TestClient(_app(db_path, recs, calls)) as tc:
        for_you = tc.get("/tmdb/recommendations").json()["for_you"]
    # Arrival first (both movies recommend it); the anime film isn't a Movies card.
    assert _ids(for_you["movie"]) == [(329865, "movie"), (155, "movie")]
    assert len(for_you["tv"]) == 10 and all(t == "tv" for _, t in _ids(for_you["tv"]))
    # All: the last ten of anything, here all shows.
    assert _ids(for_you["all"]) == _ids(for_you["tv"])
    assert not [c for c in for_you if c.startswith("anime")]
    # The ten newest shows and the two movies, each asked for once.
    assert len(calls) == len(set(calls)) == 12
    assert "/tv/100/recommendations" not in calls and "/tv/101/recommendations" not in calls


def test_for_you_needs_two_titles_in_the_tab(tmp_path: Path):
    """One anime watched: the Anime tabs have only the Because row (the same
    picks); TV, with two shows, has both."""
    db_path = _db(tmp_path)
    with TestClient(_app(db_path, RECS, [])) as tc:
        data = tc.get("/tmdb/recommendations").json()
    assert set(data["for_you"]) == {"all", "tv"}
    assert "anime" in data["because"] and "anime:movie" in data["because"]
    assert (85937, "tv") not in _ids(data["for_you"]["tv"])  # Demon Slayer


def test_uncached_details_are_looked_up_a_few_at_a_time(tmp_path: Path, monkeypatch):
    """A big import with nothing cached: at most MAX_DETAIL_LOOKUPS per
    request, newest first; the next request gets the rest."""
    from app import recommendations
    monkeypatch.setattr(recommendations, "MAX_DETAIL_LOOKUPS", 3)
    db_path = str(tmp_path / "import.db")
    init_db(db_path)
    _watch(db_path, [(100 + i, "tv", f"Show {i}", [18], "en", 1 + i) for i in range(5)],
           cached=False)
    details = {f"/tv/{100 + i}": dict(_details(100 + i, f"Show {i}", [18]),
                                      external_ids={"imdb_id": f"tt{i}"}) for i in range(5)}
    calls: list[str] = []
    with TestClient(_app(db_path, {}, calls, details=details)) as tc:
        assert tc.get("/tmdb/recommendations").status_code == 200
        first = [c for c in calls if c in details]
        tc.get("/tmdb/recommendations")
    assert sorted(first) == ["/tv/102", "/tv/103", "/tv/104"]
    assert sorted(c for c in calls if c in details) == sorted(details)
