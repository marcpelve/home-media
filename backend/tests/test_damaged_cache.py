"""Damage in the saved TMDB answers (tmdb_cache, most of the database file)
stops neither the start nor a page: the app goes on without them."""

import asyncio
import logging
import sqlite3
import time

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main
from app.db import init_db
from app.tmdb import TmdbClient


def _client(db, handler=lambda r: httpx.Response(200, json={"results": [{"id": 1}]})):
    return TmdbClient("token", db, client=httpx.AsyncClient(
        base_url="https://api.themoviedb.org/3", transport=httpx.MockTransport(handler)))


def _fill(db, n=200):
    client = _client(db)
    for i in range(n):
        client._cache_set(f"search/tv?query={i}", {"results": ["x" * 500]}, 1)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE tmdb_cache SET created_at = 0")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()


def _damage(db):
    """Overwrite the first page of the table and of its index."""
    conn = sqlite3.connect(db)
    size = conn.execute("PRAGMA page_size").fetchone()[0]
    pages = [r[0] for r in conn.execute(
        "SELECT rootpage FROM sqlite_master WHERE tbl_name = 'tmdb_cache' AND rootpage > 0")]
    conn.close()
    assert pages
    with open(db, "r+b") as f:
        for page in pages:
            f.seek((page - 1) * size)
            f.write(b"\xa5" * size)


@pytest.fixture
def damaged(tmp_path):
    db = str(tmp_path / "t.db")
    init_db(db)
    _fill(db)
    _damage(db)
    with pytest.raises(sqlite3.DatabaseError):  # it really is damaged
        conn = sqlite3.connect(db)
        try:
            conn.execute("SELECT * FROM tmdb_cache").fetchall()
        finally:
            conn.close()
    return db


def test_the_app_starts_and_home_is_answered(monkeypatch, caplog):
    db = app.main._config.db_path
    init_db(db)
    _fill(db)
    _damage(db)
    # A start repairs this now (db_copies.py). Damage that comes later, while
    # the app runs, must still stop nothing.
    monkeypatch.setattr(app.main.db_copies, "repair", lambda path: None)
    with caplog.at_level(logging.WARNING, logger="app.tmdb"), TestClient(app.main.app) as c:
        old = app.main.app.state.tmdb_client._client
        app.main.app.state.tmdb_client._token = "token"
        app.main.app.state.tmdb_client._client = _client(db)._client
        try:
            r = c.get("/tmdb/home")
        finally:
            app.main.app.state.tmdb_client._client = old
        assert r.status_code == 200 and r.json()["results"] == [{"id": 1}]
        assert c.get("/watch").status_code == 200
    said = [r.getMessage() for r in caplog.records if "tmdb cache" in r.getMessage()]
    assert len(said) == 1 and "clean up" in said[0]  # not a line per answer


def test_offline_with_a_damaged_cache_is_just_offline(damaged):
    def offline(request):
        raise httpx.ConnectError("offline", request=request)

    with pytest.raises(httpx.ConnectError):
        asyncio.run(_client(damaged, offline).home())


@pytest.mark.parametrize("payload, created", [("{not json", None), ("{}", "never")])
def test_a_damaged_row_is_asked_again(tmp_path, payload, created):
    db = str(tmp_path / "t.db")
    init_db(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO tmdb_cache (path, payload, created_at, ttl_seconds) VALUES (?, ?, ?, ?)",
                 ("trending/all/week", payload, created or time.time(), 3600))
    conn.commit()
    conn.close()
    assert asyncio.run(_client(db).home()) == {"results": [{"id": 1}]}
