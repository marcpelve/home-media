"""TMDB id collisions: movie 79744 (Susanna tutta panna) vs tv 79744 (The Rookie).

The titles table is keyed by tmdb_id alone, so these tests pin down that a
lookup or a synced doc for the other media type can't overwrite a title, and
that a title already flipped to the wrong type gets repaired.
"""

import sqlite3

from app.db import init_db
from app.library import local_poster_path, upsert_title
from app.sync import _merge_doc
from app.title_identity import evidence_type, repair_title_types

ID = 79744
ROOKIE = {"_type": "tv", "name": "The Rookie", "first_air_date": "2018-10-16",
          "poster_path": "/rookie.jpg", "overview": "Cop show."}
SUSANNA = {"_type": "movie", "title": "Susanna tutta panna",
           "release_date": "1957-09-20", "poster_path": "/susanna.jpg",
           "overview": "A young Milanese pastry chef..."}


def _db(tmp_path):
    path = str(tmp_path / "t.db")
    init_db(path)
    return path


def _row(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute("SELECT * FROM titles WHERE tmdb_id=?", (ID,)).fetchone()
    finally:
        conn.close()


def _add_progress(path, season, episode):
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO watch_progress (title_id, season, episode, position_ms, "
            "duration_ms, updated_at) VALUES (?, ?, ?, 1000, 60000, '2026-12-05 10:00:00')",
            (ID, season, episode))
        conn.commit()
    finally:
        conn.close()


def _set(path, **cols):
    conn = sqlite3.connect(path)
    try:
        for k, v in cols.items():
            conn.execute(f"UPDATE titles SET {k}=? WHERE tmdb_id=?", (v, ID))
        conn.commit()
    finally:
        conn.close()


def test_movie_lookup_does_not_overwrite_a_watched_show(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, ROOKIE)
    _add_progress(path, 8, 9)
    upsert_title(path, ID, SUSANNA)
    row = _row(path)
    assert (row["type"], row["title"]) == ("tv", "The Rookie")


def test_movie_lookup_does_not_overwrite_an_unwatched_show(tmp_path):
    # No watch history to go on: the stored title wins.
    path = _db(tmp_path)
    upsert_title(path, ID, ROOKIE)
    upsert_title(path, ID, SUSANNA)
    assert _row(path)["title"] == "The Rookie"


def test_tv_lookup_repairs_a_flipped_show(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, SUSANNA)      # flipped row, as on the user's PC
    _add_progress(path, 8, 9)            # ...but it has episode progress
    upsert_title(path, ID, ROOKIE)
    row = _row(path)
    assert (row["type"], row["title"]) == ("tv", "The Rookie")


def test_same_type_update_still_applies(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, ROOKIE)
    upsert_title(path, ID, {**ROOKIE, "overview": "Updated."})
    assert _row(path)["overview"] == "Updated."


def _doc(type_, title, ts="2099-01-01 00:00:00"):
    return {
        "tmdb_id": ID, "type": type_,
        "title": {"tmdb_id": ID, "type": type_, "title": title, "year": 1957,
                  "updated_at": ts},
        "watch": [],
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


def test_synced_movie_doc_does_not_overwrite_the_show(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, ROOKIE)
    _add_progress(path, 8, 9)
    assert _merge(path, _doc("movie", "Susanna tutta panna")) == 0
    assert _row(path)["title"] == "The Rookie"


def test_synced_tv_doc_repairs_a_flipped_show(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, SUSANNA)
    _add_progress(path, 8, 9)
    assert _merge(path, _doc("tv", "The Rookie")) > 0
    row = _row(path)
    assert (row["type"], row["title"]) == ("tv", "The Rookie")


def test_startup_repair_fixes_type_of_watched_show(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, SUSANNA)
    _add_progress(path, 8, 9)
    assert repair_title_types(path) == 1
    assert _row(path)["type"] == "tv"
    assert repair_title_types(path) == 0


def test_startup_repair_leaves_real_movies_alone(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, SUSANNA)
    _add_progress(path, None, None)      # a movie's whole-title progress row
    assert repair_title_types(path) == 0
    assert _row(path)["type"] == "movie"


def test_evidence_type(tmp_path):
    path = _db(tmp_path)
    conn = sqlite3.connect(path)
    try:
        assert evidence_type(conn, ID) is None
    finally:
        conn.close()
    _add_progress(path, 1, 1)
    conn = sqlite3.connect(path)
    try:
        assert evidence_type(conn, ID) == "tv"
    finally:
        conn.close()


def test_typed_local_poster_lookup(tmp_path):
    path = _db(tmp_path)
    upsert_title(path, ID, ROOKIE)
    assert local_poster_path(path, ID, "tv") == "/rookie.jpg"
    assert local_poster_path(path, ID, "movie") is None
    assert local_poster_path(path, ID) == "/rookie.jpg"
