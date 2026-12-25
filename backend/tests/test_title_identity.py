"""(tmdb_id, type) identity: movie 79744 (Susanna tutta panna) and tv 79744
(The Rookie) are two different titles.

Covers the startup migration of a DB written before the fix (including the
flipped row the bug left behind), that both titles can coexist, that synced
docs and progress stay with their own type, and type inference for callers
that don't send one.
"""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import watch
from app.db import init_db
from app.library import local_poster_path, upsert_title
from app.main import app
from app.sync import _merge_doc, build_title_doc, push_key_for
from app.title_identity import resolve_type

ID = 79744
ROOKIE = {"_type": "tv", "name": "The Rookie", "first_air_date": "2018-10-16",
          "poster_path": "/rookie.jpg", "overview": "Cop show."}
SUSANNA = {"_type": "movie", "title": "Susanna tutta panna",
           "release_date": "1957-09-20", "poster_path": "/susanna.jpg",
           "overview": "A young Milanese pastry chef..."}

# The three tables as they were before the type columns existed.
_OLD_SCHEMA = """
CREATE TABLE titles (
    id INTEGER PRIMARY KEY AUTOINCREMENT, tmdb_id INTEGER NOT NULL,
    imdb_id TEXT, type TEXT NOT NULL CHECK(type IN ('movie','tv')),
    title TEXT NOT NULL, year INTEGER, poster_path TEXT, backdrop_path TEXT,
    overview TEXT, runtime INTEGER, genres TEXT, first_air_date TEXT,
    status TEXT, added_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now')), device TEXT);
CREATE TABLE watch_progress (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title_id INTEGER NOT NULL,
    season INTEGER, episode INTEGER, position_ms INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0, completed INTEGER NOT NULL DEFAULT 0,
    completed_at TEXT, updated_at TEXT DEFAULT (datetime('now')), device TEXT);
CREATE TABLE downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title_id INTEGER NOT NULL,
    episode INTEGER, hash TEXT NOT NULL, file_path TEXT, size_bytes INTEGER,
    status TEXT NOT NULL DEFAULT 'queued', progress REAL NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now')), completed_at TEXT);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
"""


def _db(tmp_path):
    path = str(tmp_path / "t.db")
    init_db(path)
    return path


def _q(path, sql, args=()):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def _titles(path):
    return {r["type"]: r for r in _q(path, "SELECT * FROM titles WHERE tmdb_id=?", (ID,))}


# --- migration ---------------------------------------------------------------

def _old_db_like_the_bug_left_it(tmp_path):
    """Pre-fix DB: The Rookie's row flipped to the movie, with its progress."""
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.executescript(_OLD_SCHEMA)
    conn.execute("INSERT INTO titles (tmdb_id, type, title) VALUES (?, 'movie', "
                 "'Susanna tutta panna')", (ID,))
    conn.execute("INSERT INTO watch_progress (title_id, season, episode, "
                 "position_ms) VALUES (?, 8, 9, 1000)", (ID,))
    conn.execute("INSERT INTO titles (tmdb_id, type, title) VALUES (603, 'movie', 'The Matrix')")
    conn.execute("INSERT INTO watch_progress (title_id, position_ms) VALUES (603, 5000)")
    conn.execute("INSERT INTO downloads (title_id, episode, hash, status) "
                 "VALUES (?, 9, 'h1', 'done')", (ID,))
    conn.execute("INSERT INTO downloads (title_id, hash, status) VALUES (603, 'h2', 'done')")
    conn.commit()
    conn.close()
    return path


def test_migration_repairs_and_types_old_rows(tmp_path):
    path = _old_db_like_the_bug_left_it(tmp_path)
    init_db(path)
    assert set(_titles(path)) == {"tv"}          # flipped row is the show again
    wp = {r["title_id"]: r["type"] for r in _q(path, "SELECT * FROM watch_progress")}
    assert wp == {ID: "tv", 603: "movie"}
    dl = {r["title_id"]: r["type"] for r in _q(path, "SELECT * FROM downloads")}
    assert dl == {ID: "tv", 603: "movie"}
    idx = _q(path, "SELECT name FROM sqlite_master WHERE name='idx_titles_tmdb_type'")
    assert idx


def test_migration_backs_up_the_old_db_once(tmp_path):
    path = _old_db_like_the_bug_left_it(tmp_path)
    init_db(path)
    bak = tmp_path / "old.db.pre-type-identity.bak"
    assert bak.exists()
    old = _q(str(bak), "SELECT type, title FROM titles WHERE tmdb_id=?", (ID,))
    assert old == [{"type": "movie", "title": "Susanna tutta panna"}]
    mtime = bak.stat().st_mtime_ns
    init_db(path)
    assert bak.stat().st_mtime_ns == mtime     # not overwritten later


def test_a_backup_that_failed_is_made_on_the_next_start(tmp_path, monkeypatch):
    """Disk full: it left an empty .bak, and the next start took that for the
    backup and migrated without one."""
    path = _old_db_like_the_bug_left_it(tmp_path)
    bak = tmp_path / "old.db.pre-type-identity.bak"
    connect = sqlite3.connect

    class Full(sqlite3.Connection):
        def backup(self, *args, **kwargs):
            raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as mp:
        mp.setattr(sqlite3, "connect", lambda db, *a, **kw: connect(
            db, *a, **({"factory": Full} if str(db) == path else {}), **kw))
        with pytest.raises(sqlite3.OperationalError, match="full"):
            init_db(path)
    assert [p.name for p in tmp_path.iterdir()] == ["old.db"]
    assert set(_titles(path)) == {"movie"}       # not migrated without a backup
    bak.touch()                                  # as v0.5.0 left it
    init_db(path)
    assert _q(str(bak), "SELECT type FROM titles WHERE tmdb_id=?", (ID,)) == [{"type": "movie"}]
    assert set(_titles(path)) == {"tv"}


def test_fresh_db_gets_no_backup(tmp_path):
    _db(tmp_path)
    assert not list(tmp_path.glob("*.bak"))


def test_migration_is_idempotent_and_keeps_a_real_movie(tmp_path):
    path = _old_db_like_the_bug_left_it(tmp_path)
    init_db(path)
    upsert_title(path, ID, ROOKIE)
    upsert_title(path, ID, SUSANNA)              # both titles now exist
    init_db(path)                                # next start: no flip, no clash
    t = _titles(path)
    assert t["tv"]["title"] == "The Rookie"
    assert t["movie"]["title"] == "Susanna tutta panna"


# --- coexistence ---------------------------------------------------------------

def test_movie_and_show_with_same_id_are_separate_rows(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, ROOKIE)
    upsert_title(path, ID, SUSANNA)
    upsert_title(path, ID, {**ROOKIE, "overview": "Updated."})
    t = _titles(path)
    assert (t["tv"]["title"], t["tv"]["overview"]) == ("The Rookie", "Updated.")
    assert t["movie"]["title"] == "Susanna tutta panna"


def test_progress_is_kept_per_type(tmp_path):
    path = _db(tmp_path)
    watch.upsert_progress(path, ID, 1000, 60000, season=8, episode=9, media_type="tv")
    watch.upsert_progress(path, ID, 2000, 90000, media_type="movie")
    assert watch.get_progress(path, ID, 8, 9, media_type="tv")["position_ms"] == 1000
    assert watch.get_progress(path, ID, media_type="movie")["position_ms"] == 2000
    assert watch.get_progress(path, ID, media_type="tv") is None


def test_typed_local_poster_lookup(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, ROOKIE)
    upsert_title(path, ID, SUSANNA)
    assert local_poster_path(path, ID, "tv") == "/rookie.jpg"
    assert local_poster_path(path, ID, "movie") == "/susanna.jpg"


# --- sync -------------------------------------------------------------------------

def _doc(type_, title, watch=(), ts="2099-01-01 00:00:00"):
    return {
        "tmdb_id": ID, "type": type_,
        "title": {"tmdb_id": ID, "type": type_, "title": title, "year": 1957,
                  "updated_at": ts},
        "watch": list(watch),
    }


def _merge(path, doc):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        n = _merge_doc(conn, doc)
        conn.commit()
        return n
    finally:
        conn.close()


STALE_EPISODE = {"season": 8, "episode": 9, "position_ms": 7, "duration_ms": 9,
                 "completed": 0, "updated_at": "2099-01-01 00:00:00"}


def test_stale_movie_doc_never_touches_the_show(tmp_path):
    # The movies/79744.json the bug pushed: Susanna's name + Rookie episodes.
    path = _db(tmp_path)
    upsert_title(path, ID, ROOKIE)
    assert _merge(path, _doc("movie", "Susanna tutta panna", [STALE_EPISODE])) == 0
    assert set(_titles(path)) == {"tv"}
    assert _titles(path)["tv"]["title"] == "The Rookie"
    assert _q(path, "SELECT * FROM watch_progress") == []


def test_movie_doc_updates_the_movie_but_drops_episode_rows(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, ROOKIE)
    upsert_title(path, ID, SUSANNA)
    _merge(path, _doc("movie", "Susanna (synced)", [STALE_EPISODE]))
    t = _titles(path)
    assert (t["tv"]["title"], t["movie"]["title"]) == ("The Rookie", "Susanna (synced)")
    assert _q(path, "SELECT * FROM watch_progress") == []


def test_tv_doc_merges_episodes_as_tv(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, ROOKIE)
    _merge(path, _doc("tv", "The Rookie", [STALE_EPISODE]))
    rows = _q(path, "SELECT type, season, episode FROM watch_progress")
    assert rows == [{"type": "tv", "season": 8, "episode": 9}]


def test_docs_and_push_keys_are_typed(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, ROOKIE)
    upsert_title(path, ID, SUSANNA)
    watch.upsert_progress(path, ID, 1000, 60000, season=8, episode=9, media_type="tv")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        assert build_title_doc(conn, ID, "tv")["title"]["title"] == "The Rookie"
        movie_doc = build_title_doc(conn, ID, "movie")
        assert movie_doc["title"]["title"] == "Susanna tutta panna"
        assert movie_doc["watch"] == []
    finally:
        conn.close()
    assert push_key_for(path, ID, "tv") == f"tv:{ID}"
    assert push_key_for(path, ID, season=8, episode=9) == f"tv:{ID}"
    assert push_key_for(path, ID, "movie") == f"movie:{ID}"


# --- type inference -------------------------------------------------------------

def test_resolve_type(tmp_path):
    path = _db(tmp_path)
    conn = sqlite3.connect(path)
    try:
        assert resolve_type(conn, ID, "tv") == "tv"
        assert resolve_type(conn, ID, None, season=1) == "tv"
        assert resolve_type(conn, ID) == "movie"         # nothing known
    finally:
        conn.close()
    upsert_title(path, ID, ROOKIE)
    conn = sqlite3.connect(path)
    try:
        assert resolve_type(conn, ID) == "tv"            # only the show known
    finally:
        conn.close()


# --- Continue Watching ------------------------------------------------------------

def test_continue_watching_uses_the_typed_lookup(tmp_path):
    path = _db(tmp_path)
    watch.upsert_progress(path, ID, 1000, 60000, season=8, episode=9, media_type="tv")

    class MockTMDB:
        async def title(self, tmdb_id):  # movie-first: must not be used
            return {"title": "Susanna tutta panna", "_type": "movie"}

        async def title_typed(self, tmdb_id, media_type, need_imdb=True):
            return {"name": "The Rookie" if media_type == "tv" else "Susanna",
                    "_type": media_type}

    with TestClient(app) as client:
        app.state.db_path = path
        app.state.tmdb_client = MockTMDB()
        items = client.get("/watch").json()["items"]
    assert [(i["title"], i["type"]) for i in items] == [("The Rookie", "tv")]
    assert items[0]["poster"].endswith("&type=tv")
