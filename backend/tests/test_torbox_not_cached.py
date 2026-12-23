"""v0.3.0 item 9: a Torbox "not cached" answer expires.

check_cached trusts a stored 1 forever but a stored 0 only for
NOT_CACHED_TTL_H hours; a legacy row without checked_at counts as stale. A
failed re-check keeps the 0 and leaves checked_at alone (retried next time).
Torbox is faked by replacing TorboxClient._get with a counter; the payload
shape follows checkcached's (a dict keyed by hash when cached, empty when
not).
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import httpx
import pytest

from app import torbox as torbox_mod
from app.db import init_db
from app.torbox import TorboxClient, TorboxError

HASH = "aabbccddeeff00112233445566778899aabbccdd"


@pytest.fixture
def tb(tmp_path: Path):
    db_path = tmp_path / "nc.db"
    init_db(db_path)
    client = TorboxClient(api_key="k", db_path=db_path, client=object())
    state = {"calls": 0, "answer": {}, "raise": None}

    async def fake_get(path, params=None):
        assert path.endswith("/checkcached")
        state["calls"] += 1
        if state["raise"]:
            raise state["raise"]
        return state["answer"]

    client._get = fake_get
    return client, state, db_path


def _row(db_path, hash=HASH):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(
            "SELECT cached, checked_at FROM debrid_state WHERE hash = ?", (hash,)
        ).fetchone()
    finally:
        conn.close()


def _put(db_path, cached, checked_sql):
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO debrid_state (hash, cached, torbox_added, added_at, checked_at) "
            f"VALUES (?, ?, 0, datetime('now', '-30 days'), {checked_sql})",
            (HASH, cached),
        )
        conn.commit()
    finally:
        conn.close()


def test_fresh_not_cached_is_trusted(tb):
    client, state, db_path = tb
    assert asyncio.run(client.check_cached(HASH)) is False
    assert asyncio.run(client.check_cached(HASH)) is False
    assert state["calls"] == 1
    assert _row(db_path)[1] is not None


def test_stale_not_cached_rechecks(tb):
    client, state, db_path = tb
    _put(db_path, 0, "datetime('now', '-7 hours')")
    state["answer"] = {HASH: {"name": "x"}}
    assert asyncio.run(client.check_cached(HASH)) is True
    assert state["calls"] == 1
    assert _row(db_path)[0] == 1


def test_not_cached_just_inside_ttl_is_trusted(tb):
    client, state, db_path = tb
    _put(db_path, 0, "datetime('now', '-5 hours')")
    assert asyncio.run(client.check_cached(HASH)) is False
    assert state["calls"] == 0


def test_expiry_follows_the_clock(tb, monkeypatch):
    client, state, db_path = tb
    assert asyncio.run(client.check_cached(HASH)) is False
    assert state["calls"] == 1
    later = torbox_mod._utcnow() + torbox_mod.timedelta(hours=torbox_mod.NOT_CACHED_TTL_H, minutes=1)
    monkeypatch.setattr(torbox_mod, "_utcnow", lambda: later)
    assert asyncio.run(client.check_cached(HASH)) is False
    assert state["calls"] == 2


def test_cached_is_trusted_for_a_week_then_asked_again(tb):
    client, state, db_path = tb
    _put(db_path, 1, "datetime('now', '-6 days')")
    assert asyncio.run(client.check_cached(HASH)) is True
    assert state["calls"] == 0


def test_an_old_cached_answer_is_asked_again(tb):
    """1,099 of the user's 2,138 cached answers were over two weeks old."""
    client, state, db_path = tb
    _put(db_path, 1, "datetime('now', '-8 days')")
    state["raise"] = RuntimeError("network down")
    assert asyncio.run(client.check_cached(HASH)) is True  # kept when it can't ask
    state["raise"] = None
    assert asyncio.run(client.check_cached(HASH)) is False  # Torbox dropped it
    assert _row(db_path)[0] == 0


def test_legacy_null_checked_at_rechecks(tb):
    client, state, db_path = tb
    _put(db_path, 0, "NULL")
    assert asyncio.run(client.check_cached(HASH)) is False
    assert state["calls"] == 1
    assert _row(db_path)[1] is not None


def test_failed_recheck_keeps_zero_and_retries(tb):
    client, state, db_path = tb
    _put(db_path, 0, "datetime('now', '-7 hours')")
    before = _row(db_path)
    state["raise"] = RuntimeError("network down")
    assert asyncio.run(client.check_cached(HASH)) is False
    assert _row(db_path) == before  # checked_at untouched
    state["raise"] = None
    state["answer"] = {HASH: {}}
    assert asyncio.run(client.check_cached(HASH)) is True
    assert state["calls"] == 2


def test_migration_is_idempotent(tmp_path: Path):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE debrid_state (hash TEXT PRIMARY KEY, cached INTEGER NOT NULL "
                 "DEFAULT 0, torbox_added INTEGER NOT NULL DEFAULT 0, added_at TEXT, note TEXT)")
    conn.execute("INSERT INTO debrid_state (hash, cached) VALUES (?, 0)", (HASH,))
    conn.commit()
    conn.close()
    init_db(db_path)
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(debrid_state)")}
        row = conn.execute("SELECT cached, checked_at FROM debrid_state").fetchone()
    finally:
        conn.close()
    assert "checked_at" in cols
    assert row == (0, None)


def test_upsert_refreshes_checked_at(tb):
    client, state, db_path = tb
    _put(db_path, 0, "datetime('now', '-7 hours')")
    old = _row(db_path)[1]
    client._state_upsert(HASH, 1, 1, None)
    assert _row(db_path)[1] > old


def test_many_hashes_are_checked_in_one_request(tmp_path: Path):
    """v0.4.0: a source list's hashes go to checkcached together (format=list,
    comma-separated) instead of one request each; known answers aren't asked."""
    db_path = tmp_path / "many.db"
    init_db(db_path)
    client = TorboxClient(api_key="k", db_path=db_path, client=object())
    calls = []
    a, b, c = "a" * 40, "b" * 40, "c" * 40

    async def fake_get(path, params=None):
        calls.append(params)
        # Torbox's list format: the cached ones, with their hash.
        return [{"hash": b.upper(), "name": "x", "size": 1}]

    client._get = fake_get
    flags = asyncio.run(client.check_cached_many([a, b, a]))
    assert flags == {a: False, b: True}
    assert len(calls) == 1 and calls[0]["format"] == "list"
    assert sorted(calls[0]["hash"].split(",")) == [a, b]
    # Both answers are stored: a second list only asks about the new hash.
    flags = asyncio.run(client.check_cached_many([a, b, c]))
    assert flags == {a: False, b: True, c: False}
    assert len(calls) == 2 and calls[1]["hash"] == c


def test_a_failed_batch_falls_back_to_one_by_one(tmp_path: Path):
    db_path = tmp_path / "fb.db"
    init_db(db_path)
    client = TorboxClient(api_key="k", db_path=db_path, client=object())
    a, b = "a" * 40, "b" * 40

    async def fake_get(path, params=None):
        if "," in params["hash"]:
            raise TorboxError("checkcached", 422, None, "bad hash")
        return {params["hash"]: {"name": "x"}} if params["hash"] == a else {}

    client._get = fake_get
    assert asyncio.run(client.check_cached_many([a, b])) == {a: True, b: False}


@pytest.mark.parametrize("error", [httpx.ReadTimeout("slow"), httpx.ConnectError("down"),
                                   TorboxError("checkcached", 503, None, None),
                                   TorboxError("checkcached", 429, "RATE_LIMIT_EXCEEDED", None)])
def test_torbox_down_costs_one_request_not_one_per_source(tmp_path: Path, error):
    """It asked for every hash again, one after another, each up to the
    timeout: 40 sources could hold the list for 20 minutes."""
    db_path = tmp_path / "down.db"
    init_db(db_path)
    client = TorboxClient(api_key="k", db_path=db_path, client=object())
    known, old = "a" * 40, "b" * 40
    client._state_upsert(known, 1, 0, None)
    client._state_upsert(old, 1, 0, None)
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE debrid_state SET checked_at = datetime('now', '-30 days') WHERE hash = ?",
                 (old,))
    conn.commit()
    conn.close()
    calls = []

    async def fake_get(path, params=None):
        calls.append(params)
        raise error

    client._get = fake_get
    new = [f"{i:040d}" for i in range(250)]
    flags = asyncio.run(client.check_cached_many([known, old, *new]))
    assert len(calls) == 1
    assert flags[known] is True and flags[old] is True
    assert not any(flags[h] for h in new)
    assert _row(db_path, new[0]) is None  # nothing stored: asked again next time
