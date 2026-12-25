"""The daily copy of the database, and what a start does with a missing or
damaged one (app/db_copies.py)."""
import os
import shutil
import sqlite3
import time
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db_copies, main
from app.db import get_db, init_db
from app.hdr import MARKER

EPISODES = 600


@pytest.fixture
def db(tmp_path):
    """A database with history, settings and a TMDB cache, closed."""
    path = tmp_path / "home_media.db"
    fill(path)
    return path


def fill(path, episodes=EPISODES):
    init_db(path)
    conn = get_db(path)
    conn.execute("INSERT INTO titles (tmdb_id, type, title) VALUES (1, 'tv', 'Show')")
    conn.executemany(
        "INSERT INTO watch_progress (title_id, type, season, episode, completed, device) "
        "VALUES (1, 'tv', 1, ?, 1, 'A')", [(e,) for e in range(1, episodes + 1)])
    conn.executemany("INSERT INTO settings VALUES (?, ?)", [("device_id", "A"), ("audio_lang", "ja")])
    conn.executemany("INSERT INTO tmdb_cache VALUES (?, ?, 0, 60)", [(f"/tv/{i}", "x" * 3000) for i in range(100)])
    conn.execute("INSERT INTO remote_seen (scope, key, version, data_ts) VALUES ('s', 'tv-1', 'v', '')")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()


def ask(path, sql):
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def rows(path):
    return ask(path, "SELECT COUNT(*) FROM watch_progress")[0][0]


def pages(path, table):
    """The pages of *table*, without the first one of the file."""
    try:
        return [p for (p,) in ask(path, f"SELECT pageno FROM dbstat WHERE name = '{table}' AND pageno > 1")]
    except sqlite3.OperationalError:  # this Python's SQLite has no dbstat
        root = ask(path, f"SELECT rootpage FROM sqlite_master WHERE name = '{table}'")[0][0]
        return [root]


def spoil(path, page, junk=b"\xde\xad\xbe\xef" * 1024):
    with open(path, "r+b") as f:
        f.seek((page - 1) * 4096)
        f.write(junk)


def start(path):
    """What a start of the app does with the database."""
    said = db_copies.repair(path)
    init_db(path)
    return said


# ---- the daily copy ----

def test_the_copy_has_everything_but_the_cache(db):
    copy = db_copies.daily(db, date(2026, 12, 25))
    assert copy == db.parent / "backups" / "home_media-2026-12-25.db"
    assert rows(copy) == EPISODES
    assert ask(copy, "SELECT value FROM settings WHERE key = 'audio_lang'") == [("ja",)]
    kept = lambda p: {n for (n,) in ask(p, "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
    assert kept(db) - kept(copy) == {"tmdb_cache", "remote_seen"}
    assert copy.stat().st_size < db.stat().st_size / 3
    assert [p.name for p in copy.parent.iterdir()] == [copy.name]  # nothing temporary left


def test_one_a_day_and_the_newest_fourteen(db):
    for day in range(1, 21):
        assert db_copies.daily(db, date(2026, 12, day))
        assert db_copies.daily(db, date(2026, 12, day)) is None
    names = [p.name for p in db_copies.copies(db)]
    assert len(names) == 14
    assert names[0] == "home_media-2026-12-20.db" and names[-1] == "home_media-2026-12-07.db"


def test_the_copy_is_made_while_the_database_is_in_use(db):
    other = get_db(db)
    other.execute("UPDATE watch_progress SET position_ms = 5 WHERE episode = 1")  # not committed
    copy = db_copies.daily(db)
    assert ask(copy, "SELECT position_ms FROM watch_progress WHERE episode = 1") == [(0,)]
    other.commit()
    other.close()


def test_an_empty_database_doesnt_push_copies_out(db):
    good = db_copies.daily(db, date(2026, 12, 1))
    conn = sqlite3.connect(str(db))
    conn.execute("DELETE FROM watch_progress")
    conn.commit()
    conn.close()
    assert db_copies.daily(db, date(2026, 12, 2)) is None
    assert db_copies.copies(db) == [good]


def test_a_new_install_gets_a_copy_too(tmp_path):
    init_db(tmp_path / "home_media.db")
    assert db_copies.daily(tmp_path / "home_media.db")


def test_a_copy_doesnt_say_a_display_is_switched(db):
    conn = sqlite3.connect(str(db))
    conn.execute("INSERT INTO settings VALUES (?, 'x')", (MARKER,))
    conn.commit()
    conn.close()
    assert ask(db_copies.daily(db), f"SELECT * FROM settings WHERE key = '{MARKER}'") == []


def test_a_damaged_history_is_never_copied_over_good_ones(db):
    good = db_copies.daily(db, date(2026, 12, 1))
    spoil(db, pages(db, "watch_progress")[-1])
    with pytest.raises(sqlite3.DatabaseError):
        db_copies.daily(db, date(2026, 12, 2))
    assert [p.name for p in good.parent.iterdir()] == [good.name]


# ---- a start ----

def test_a_good_database_is_left_alone(db):
    before = db.read_bytes()
    assert db_copies.repair(db) is None
    assert not (db.parent / "backups").exists()
    assert db.read_bytes() == before


def test_a_new_install_starts_empty_without_a_word(tmp_path):
    db = tmp_path / "home_media.db"
    assert start(db) is None
    assert rows(db) == 0


def test_a_damaged_cache_loses_nothing(db):
    for page in pages(db, "tmdb_cache")[:3]:
        spoil(db, page)
    assert start(db) is None
    assert rows(db) == EPISODES
    assert ask(db, "PRAGMA integrity_check") == [("ok",)]
    assert ask(db, "SELECT COUNT(*) FROM tmdb_cache") == [(0,)]
    aside = list((db.parent / "backups").iterdir())
    assert len(aside) == 1 and (aside[0] / "home_media.db").stat().st_size  # kept


DAMAGE = {
    "watch history": lambda db: spoil(db, pages(db, "watch_progress")[-1]),
    "settings": lambda db: spoil(db, pages(db, "settings")[0]),
    "zeros": lambda db: spoil(db, pages(db, "watch_progress")[-1], bytes(4096)),
    "the first page": lambda db: spoil(db, 1),
    "not a database": lambda db: db.write_bytes(b"hello" * 5000),
    "cut off": lambda db: os.truncate(db, 4096 * 5),
    "an empty file": lambda db: os.truncate(db, 0),
    "gone": lambda db: db.unlink(),
}


@pytest.mark.parametrize("what", DAMAGE)
def test_the_newest_copy_is_put_back(db, what):
    db_copies.daily(db, date(2026, 12, 23))
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE settings SET value = 'en' WHERE key = 'audio_lang'")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    db_copies.daily(db, date(2026, 12, 24))
    DAMAGE[what](db)
    said = start(db)
    assert said == {"reason": "missing" if what in ("an empty file", "gone") else "damaged", "copy": "2026-12-24"}
    assert rows(db) == EPISODES
    assert ask(db, "SELECT value FROM settings WHERE key = 'audio_lang'") == [("en",)]
    assert ask(db, "SELECT COUNT(*) FROM remote_seen") == [(0,)]  # so the next sync reads everything
    assert start(db) is None  # once is enough


def test_an_old_wal_goes_aside_with_the_database(db):
    db_copies.daily(db)
    for suffix in ("-wal", "-shm"):
        db.with_name(db.name + suffix).write_bytes(b"left behind" * 100)
    db.unlink()
    assert start(db)["copy"]
    aside = [p for p in (db.parent / "backups").iterdir() if p.is_dir()]
    assert {p.name for p in aside[0].iterdir()} == {"home_media.db-wal", "home_media.db-shm"}
    assert rows(db) == EPISODES


def test_a_damaged_copy_is_passed_over(db):
    db_copies.daily(db, date(2026, 12, 23))
    spoil(db_copies.daily(db, date(2026, 12, 24)), 1)
    db.write_bytes(b"hello" * 5000)
    assert start(db) == {"reason": "damaged", "copy": "2026-12-23"}
    assert rows(db) == EPISODES


def test_without_a_copy_it_starts_empty_and_keeps_the_file(db):
    spoil(db, 1)
    broken = db.read_bytes()
    assert start(db) == {"reason": "damaged", "copy": None}
    assert rows(db) == 0
    aside = [p for p in (db.parent / "backups").iterdir() if p.is_dir()]
    assert (aside[0] / "home_media.db").read_bytes() == broken


def test_a_locked_database_is_not_replaced(db, monkeypatch):
    db_copies.daily(db)
    holder = sqlite3.connect(str(db))
    holder.execute("PRAGMA locking_mode = EXCLUSIVE")
    holder.execute("BEGIN EXCLUSIVE")
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{"timeout": 0.05, **k}))
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        db_copies.repair(db)
    holder.close()
    assert rows(db) == EPISODES


def test_a_full_disk_leaves_the_files_where_they_are(db, monkeypatch):
    db_copies.daily(db)
    db.write_bytes(b"hello" * 5000)

    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(shutil, "copyfile", full)
    with pytest.raises(OSError):
        db_copies.repair(db)
    assert db.read_bytes() == b"hello" * 5000


def test_a_row_that_breaks_a_rule_is_not_damage(db):
    """Older versions could write such rows, and the database is fine."""
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA ignore_check_constraints = ON")
    conn.execute("UPDATE titles SET type = 'series'")
    conn.commit()
    conn.close()
    assert ask(db, "PRAGMA integrity_check") != [("ok",)]
    assert start(db) is None
    assert not (db.parent / "backups").exists()
    assert rows(db_copies.daily(db)) == EPISODES


# ---- in the app ----

def app_db():
    return Path(main._config.db_path)


def test_the_page_is_told():
    fill(app_db())
    db_copies.daily(app_db(), date(2026, 12, 24))
    app_db().write_bytes(b"hello" * 5000)
    with TestClient(main.app) as client:
        assert client.get("/health").json()["database"] == {"reason": "damaged", "copy": "2026-12-24"}
        assert client.get("/settings").status_code == 200
    with TestClient(main.app) as client:
        assert "database" not in client.get("/health").json()


def wait_for(true):
    until = time.monotonic() + 10
    while not true():
        assert time.monotonic() < until
        time.sleep(0.01)


def test_the_app_makes_a_copy_but_not_during_a_film(monkeypatch):
    playing, looked, asked = [True], [], []
    monkeypatch.setattr(main, "COPY_FIRST_S", 0)
    monkeypatch.setattr(main, "COPY_EVERY_S", 0.01)
    monkeypatch.setattr(main.PlaybackWatcher, "active",
                        property(lambda self: looked.append(1) or playing[0]))
    daily = db_copies.daily
    monkeypatch.setattr(db_copies, "daily", lambda path: asked.append(path) or daily(path))
    with TestClient(main.app):
        wait_for(lambda: len(looked) > 3)
        assert asked == []
        playing[0] = False
        wait_for(lambda: db_copies.copies(app_db()))
