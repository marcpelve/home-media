"""Tests for the cloud storage sync engine (P-M3a): push / pull / LWW merge.

Uses a tmp SQLite DB (init_db) + LocalFolderBackend (tmp folder). Titles and
watch rows are inserted with direct SQL and EXPLICIT timestamp strings so the
LWW direction is controlled (e.g. local "2026-01-01 10:00:00" vs doc
"2026-01-02T10:00:00Z").
"""

import json
import sqlite3

from app.db import init_db
from app.title_identity import resolve_type
from app.storage import LocalFolderBackend, doc_is_valid
from app.sync import (
    pending_push_count,
    pull,
    push_title,
    record_sync_status,
    sync_all_cloud,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _conn(db_path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def _add_title(db_path, tmdb_id, type_, title, updated_at, **kw) -> None:
    conn = _conn(db_path)
    try:
        conn.execute(
            "INSERT INTO titles (tmdb_id, type, title, updated_at, poster_path, "
            "backdrop_path, overview, imdb_id, genres, device) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tmdb_id,
                type_,
                title,
                updated_at,
                kw.get("poster_path"),
                kw.get("backdrop_path"),
                kw.get("overview"),
                kw.get("imdb_id"),
                json.dumps(kw["genres"]) if kw.get("genres") else None,
                kw.get("device"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _add_watch(
    db_path,
    title_id,
    updated_at,
    season=None,
    episode=None,
    position_ms=0,
    duration_ms=0,
    completed=0,
    completed_at=None,
    device=None,
    type_=None,
) -> None:
    conn = _conn(db_path)
    try:
        # Rows are typed like the app writes them: episodes are tv, else the
        # title's type (movie and tv TMDB ids collide).
        type_ = resolve_type(conn, title_id, type_, season, episode)
        conn.execute(
            "INSERT INTO watch_progress (title_id, type, season, episode, "
            "position_ms, duration_ms, completed, completed_at, device, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (title_id, type_, season, episode, position_ms, duration_ms,
             completed, completed_at, device, updated_at),
        )
        conn.commit()
    finally:
        conn.close()


def _doc(tmdb_id, title, updated_at, type_="movie", watch=None, **title_kw) -> dict:
    """Build a minimal valid per-title doc for writing to a backend."""
    t = {"tmdb_id": tmdb_id, "type": type_, "title": title, "updated_at": updated_at}
    t.update(title_kw)
    return {
        "version": 1,
        "key": f"{type_}:{tmdb_id}",
        "tmdb_id": tmdb_id,
        "type": type_,
        "title": t,
        "watch": watch if watch is not None else [],
        "updated_at": updated_at,
    }


def _watch_entry(position_ms, duration_ms, completed, updated_at,
                 season=None, episode=None, completed_at=None, device=None):
    return {
        "season": season,
        "episode": episode,
        "position_ms": position_ms,
        "duration_ms": duration_ms,
        "completed": completed,
        "completed_at": completed_at,
        "device": device,
        "updated_at": updated_at,
    }


# ---------------------------------------------------------------------------
# push_title
# ---------------------------------------------------------------------------


def test_push_title_writes_doc(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix", "2026-01-01 10:00:00",
               poster_path="/p.jpg", device="dev-a")
    _add_watch(db, 603, "2026-01-01 11:00:00", position_ms=5000,
               duration_ms=100000, device="dev-a")

    be = LocalFolderBackend(tmp_path / "store")
    assert push_title(be, db, "movie:603") is True

    doc = be.read_title("movie:603")
    assert doc_is_valid(doc)
    assert doc["tmdb_id"] == 603
    assert doc["type"] == "movie"
    assert doc["title"]["title"] == "The Matrix"
    assert doc["title"]["poster_path"] == "/p.jpg"
    assert doc["title"]["device"] == "dev-a"
    assert doc["watch"][0]["position_ms"] == 5000
    # watch updated_at is stored verbatim (SQLite form) in the doc.
    assert doc["watch"][0]["updated_at"] == "2026-01-01 11:00:00"


def test_push_title_missing_title(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    be = LocalFolderBackend(tmp_path / "store")
    assert push_title(be, db, "movie:999") is False
    assert be.read_title("movie:999") is None


# ---------------------------------------------------------------------------
# pull / LWW merge
# ---------------------------------------------------------------------------


def test_pull_inserts_new_watch_row(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix", "2026-01-01 10:00:00")

    be = LocalFolderBackend(tmp_path / "store")
    # Doc title timestamp equals the local title's so only the watch insert
    # counts as a change (the title LWW is a no-op here).
    doc = _doc(603, "The Matrix", "2026-01-01 10:00:00")
    doc["watch"] = [_watch_entry(1234, 200000, 1, "2026-01-02T09:00:00Z",
                                 completed_at="2026-01-02T09:00:00Z",
                                 device="dev-b")]
    be.write_title("movie:603", doc)

    changed, errors, _remote = pull(be, db)
    assert errors == []
    assert changed == 1

    conn = _conn(db)
    row = conn.execute(
        "SELECT * FROM watch_progress WHERE title_id = 603"
    ).fetchone()
    conn.close()
    assert row is not None
    assert row["position_ms"] == 1234
    assert row["completed"] == 1
    # inserted with the DOC's updated_at verbatim (provenance preserved).
    assert row["completed_at"] == "2026-01-02T09:00:00Z"
    assert row["updated_at"] == "2026-01-02T09:00:00Z"


def test_pull_lww_title_both_directions(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix", "2026-01-01 10:00:00",
               overview="old", poster_path="/old.jpg")
    be = LocalFolderBackend(tmp_path / "store")

    # Newer doc wins: fields + updated_at (verbatim) updated.
    doc = _doc(603, "The Matrix Reloaded", "2026-01-02T10:00:00Z",
               overview="new", poster_path="/new.jpg")
    be.write_title("movie:603", doc)
    changed, errors, _remote = pull(be, db)
    assert errors == []
    assert changed >= 1
    conn = _conn(db)
    row = conn.execute("SELECT * FROM titles WHERE tmdb_id = 603").fetchone()
    conn.close()
    assert row["title"] == "The Matrix Reloaded"
    assert row["overview"] == "new"
    assert row["poster_path"] == "/new.jpg"
    assert row["updated_at"] == "2026-01-02T10:00:00Z"

    # Newer local row is untouched (the doc is now older).
    conn = _conn(db)
    conn.execute(
        "UPDATE titles SET title = 'Local Wins', overview = 'local', "
        "updated_at = '2026-01-03 10:00:00' WHERE tmdb_id = 603"
    )
    conn.commit()
    conn.close()
    doc2 = _doc(603, "Doc Again", "2026-01-01T10:00:00Z", overview="stale")
    be.write_title("movie:603", doc2)
    changed, errors, _remote = pull(be, db)
    assert errors == []
    assert changed == 0
    conn = _conn(db)
    row = conn.execute("SELECT * FROM titles WHERE tmdb_id = 603").fetchone()
    conn.close()
    assert row["title"] == "Local Wins"
    assert row["overview"] == "local"
    assert row["updated_at"] == "2026-01-03 10:00:00"


def test_pull_lww_watch_row_both_directions(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix", "2026-01-01 10:00:00")
    _add_watch(db, 603, "2026-01-01 11:00:00", position_ms=1000)
    be = LocalFolderBackend(tmp_path / "store")

    # Newer doc wins for the watch row. The doc title timestamp equals the
    # local title's so only the watch update counts as a change.
    doc = _doc(603, "The Matrix", "2026-01-01 10:00:00")
    doc["watch"] = [_watch_entry(9999, 100000, 1, "2026-01-02T10:00:00Z",
                                 device="dev-b")]
    be.write_title("movie:603", doc)
    changed, errors, _remote = pull(be, db)
    assert errors == []
    assert changed == 1
    conn = _conn(db)
    row = conn.execute(
        "SELECT * FROM watch_progress WHERE title_id = 603"
    ).fetchone()
    conn.close()
    assert row["position_ms"] == 9999
    assert row["completed"] == 1
    assert row["updated_at"] == "2026-01-02T10:00:00Z"

    # Newer local row untouched.
    conn = _conn(db)
    conn.execute(
        "UPDATE watch_progress SET position_ms = 5, "
        "updated_at = '2026-01-03 10:00:00' WHERE title_id = 603"
    )
    conn.commit()
    conn.close()
    doc2 = _doc(603, "The Matrix", "2026-01-01T10:00:00Z")
    doc2["watch"] = [_watch_entry(7777, 100000, 0, "2026-01-01T10:00:00Z",
                                  device="dev-b")]
    be.write_title("movie:603", doc2)
    changed, errors, _remote = pull(be, db)
    assert errors == []
    assert changed == 0
    conn = _conn(db)
    row = conn.execute(
        "SELECT * FROM watch_progress WHERE title_id = 603"
    ).fetchone()
    conn.close()
    assert row["position_ms"] == 5
    assert row["updated_at"] == "2026-01-03 10:00:00"


def test_pull_skips_unknown_movie_doc_with_only_episode_rows(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    be = LocalFolderBackend(tmp_path / "store")
    doc = _doc(999, "Ghost", "2026-01-02T10:00:00Z")
    doc["watch"] = [_watch_entry(1, 2, 0, "2026-01-02T10:00:00Z", season=1,
                                 episode=2, device="dev-b")]
    be.write_title("movie:999", doc)

    changed, errors, _remote = pull(be, db)
    assert errors == []
    assert changed == 0

    conn = _conn(db)
    titles = conn.execute("SELECT * FROM titles").fetchall()
    watches = conn.execute("SELECT * FROM watch_progress").fetchall()
    conn.close()
    # A movie doc whose only watch rows are episodes (the old tmdb_id-only
    # bug's movies/<id> docs) has no valid progress: nothing is created.
    assert titles == []
    assert watches == []


# ---------------------------------------------------------------------------
# sync_all_cloud
# ---------------------------------------------------------------------------


def test_sync_all_cloud_converges_two_devices(tmp_path):
    dbA = tmp_path / "a.db"
    dbB = tmp_path / "b.db"
    init_db(dbA)
    init_db(dbB)
    be = LocalFolderBackend(tmp_path / "store")

    # Device A: a title + a watch row. Device B already has the same local
    # title but no watch row yet.
    _add_title(dbA, 603, "movie", "The Matrix", "2026-01-01 10:00:00")
    _add_watch(dbA, 603, "2026-01-01 11:00:00", position_ms=1000,
               duration_ms=100000, device="dev-a")
    _add_title(dbB, 603, "movie", "The Matrix", "2026-01-01 10:00:00")

    # Push from A -> shared store.
    result = sync_all_cloud(be, dbA)
    assert result["error"] is None
    assert result["pushed"] == 1

    # Pull into B: B gains A's watch row.
    changed, errors, _remote = pull(be, dbB)
    assert errors == []
    assert changed == 1
    conn = _conn(dbB)
    b_row = conn.execute(
        "SELECT * FROM watch_progress WHERE title_id = 603"
    ).fetchone()
    conn.close()
    assert b_row is not None
    assert b_row["position_ms"] == 1000

    # Change a watch row in B with a newer timestamp, then sync B (pushes it).
    conn = _conn(dbB)
    conn.execute(
        "UPDATE watch_progress SET position_ms = 5555, completed = 1, "
        "updated_at = '2026-01-05 10:00:00' WHERE title_id = 603"
    )
    conn.commit()
    conn.close()
    sync_all_cloud(be, dbB)

    # Pull into A: A's state equals B's for that row.
    pull(be, dbA)
    conn = _conn(dbA)
    a_row = conn.execute(
        "SELECT * FROM watch_progress WHERE title_id = 603"
    ).fetchone()
    conn.close()
    conn = _conn(dbB)
    b_row2 = conn.execute(
        "SELECT * FROM watch_progress WHERE title_id = 603"
    ).fetchone()
    conn.close()
    assert a_row["position_ms"] == b_row2["position_ms"] == 5555
    assert a_row["completed"] == b_row2["completed"] == 1
    assert a_row["updated_at"] == b_row2["updated_at"]


class _FakeBackend:
    """A backend whose read_title raises for one key (to exercise pull's
    per-title error isolation)."""

    def __init__(self, keys):
        self._keys = list(keys)

    def list_titles(self):
        return list(self._keys)

    def read_title(self, key):
        if key == "movie:1":
            raise RuntimeError("boom")
        return None

    def write_title(self, key, data):
        pass

    def delete_title(self, key):
        pass


def test_sync_all_cloud_records_error(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    be = _FakeBackend(["movie:1"])
    # Must not raise: the bad doc is recorded, not fatal.
    result = sync_all_cloud(be, db)
    assert result["error"] is not None
    assert "movie:1" in result["error"]
    assert "RuntimeError" in result["error"]


class _RecordingBackend:
    """A dict-backed backend that records write_title calls."""

    def __init__(self, remote: dict | None = None):
        self.docs = dict(remote or {})
        self.writes: list[str] = []

    def list_titles(self):
        return list(self.docs)

    def read_title(self, key):
        return self.docs.get(key)

    def write_title(self, key, data):
        self.docs[key] = data
        self.writes.append(key)

    def delete_title(self, key):
        self.docs.pop(key, None)


def _seed_remote(db, be, key) -> None:
    """Push the local doc for *key* to *be*, then clear the write log."""
    push_title(be, db, key)
    be.writes.clear()


def test_sync_all_cloud_skips_push_when_unchanged(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix", "2026-01-01 10:00:00")
    _add_watch(db, 603, "2026-01-01 11:00:00", position_ms=1000)
    be = _RecordingBackend()
    _seed_remote(db, be, "movie:603")

    # Local data ts == remote data ts: nothing to push.
    result = sync_all_cloud(be, db)
    assert result["error"] is None
    assert result["pushed"] == 0
    assert be.writes == []


def test_sync_all_cloud_pushes_when_local_newer(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix", "2026-01-02 10:00:00")
    _add_watch(db, 603, "2026-01-01 09:00:00", position_ms=1000)
    be = _RecordingBackend()
    # Seed the remote with a strictly OLDER doc (older title ts, no watch).
    be.docs["movie:603"] = _doc(603, "The Matrix", "2026-01-01T10:00:00Z")
    be.writes.clear()

    result = sync_all_cloud(be, db)
    assert result["error"] is None
    assert result["pushed"] == 1
    assert be.writes == ["movie:603"]
    # The pushed doc is the local one (its data ts is strictly newer).
    assert be.docs["movie:603"]["title"]["updated_at"] == "2026-01-02 10:00:00"


def test_sync_all_cloud_pushes_when_remote_missing(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix", "2026-01-01 10:00:00")
    _add_watch(db, 603, "2026-01-01 09:00:00", position_ms=1000)
    be = _RecordingBackend()  # empty remote: self-heal must push

    result = sync_all_cloud(be, db)
    assert result["error"] is None
    assert result["pushed"] == 1
    assert be.writes == ["movie:603"]
    assert be.docs["movie:603"]["title"]["title"] == "The Matrix"


def test_sync_all_cloud_does_not_push_when_local_older(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix", "2026-01-01 10:00:00")
    be = _RecordingBackend()
    # Remote doc is strictly newer than the local one before the sync.
    be.docs["movie:603"] = _doc(603, "The Matrix", "2026-01-05T10:00:00Z")
    be.writes.clear()

    # Pull absorbs the newer remote doc first, so at push time the local
    # data ts equals the remote's: no redundant write is issued.
    result = sync_all_cloud(be, db)
    assert result["error"] is None
    assert result["pushed"] == 0
    assert be.writes == []


# ---------------------------------------------------------------------------
# sync_status + pending
# ---------------------------------------------------------------------------


def test_record_and_pending(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 603, "movie", "The Matrix", "2026-01-01 10:00:00")
    _add_watch(db, 603, "2026-01-01 11:00:00", position_ms=1000)  # old

    # record_sync_status writes a single row with last_push_at = now.
    record_sync_status(db, 3, None)
    conn = _conn(db)
    row = conn.execute("SELECT * FROM sync_status").fetchone()
    conn.close()
    assert row is not None
    assert row["pending_count"] == 3
    assert row["last_push_at"] is not None

    # Pin last_push_at to a controlled value so the pending count is exact,
    # with nothing left over from that sync (test_sync_pending.py has that).
    conn = _conn(db)
    conn.execute("UPDATE sync_status SET last_push_at = '2026-01-02 00:00:00', pending_count = 0")
    conn.commit()
    conn.close()

    # Only a row from this PC newer than last_push_at counts as pending
    # (rows from the other PC are covered in test_sync_pending.py).
    conn = _conn(db)
    conn.execute("INSERT INTO settings (key, value) VALUES ('device_id', 'dev-pc')")
    conn.commit()
    conn.close()
    _add_watch(db, 603, "2026-01-03 00:00:00", season=1, episode=2,
               position_ms=2000, device="dev-pc")
    assert pending_push_count(db) == 1


# ---------------------------------------------------------------------------
# Fresh install: synced progress creates its title (Continue Watching)
# ---------------------------------------------------------------------------


def _rookie_doc():
    return _doc(
        79744, "The Rookie", "2026-12-05T20:00:00Z", type_="tv",
        watch=[
            _watch_entry(650000, 2488000, 0, "2026-12-05T21:50:00Z",
                         season=8, episode=9, device="marcp"),
            _watch_entry(0, 0, 1, "2026-11-30T20:00:00Z", season=8,
                         episode=8, completed_at="2026-11-30T20:00:00Z",
                         device="marcp"),
        ],
        year=2018, poster_path="/rookie.jpg", overview="Cop show.",
        genres=["Crime", "Drama"], device="marcp",
    )


def test_pull_creates_watched_title_on_fresh_db(tmp_path):
    db = tmp_path / "fresh.db"
    init_db(db)
    be = LocalFolderBackend(tmp_path / "store")
    be.write_title("tv:79744", _rookie_doc())

    changed, errors, _remote = pull(be, db)
    assert errors == []
    assert changed == 3  # title + two episode rows

    conn = _conn(db)
    t = conn.execute("SELECT * FROM titles").fetchall()
    w = conn.execute(
        "SELECT type, season, episode, position_ms, completed, device, updated_at "
        "FROM watch_progress ORDER BY episode"
    ).fetchall()
    conn.close()
    assert [(r["tmdb_id"], r["type"], r["title"], r["year"], r["poster_path"],
             r["device"], r["updated_at"]) for r in t] == [
        (79744, "tv", "The Rookie", 2018, "/rookie.jpg", "marcp",
         "2026-12-05T20:00:00Z")]
    assert json.loads(t[0]["genres"]) == ["Crime", "Drama"]
    assert [tuple(r) for r in w] == [
        ("tv", 8, 8, 0, 1, "marcp", "2026-11-30T20:00:00Z"),
        ("tv", 8, 9, 650000, 0, "marcp", "2026-12-05T21:50:00Z"),
    ]


def test_created_title_is_not_pushed_back(tmp_path):
    # The copied rows keep the doc's timestamps, so the push comparison finds
    # nothing newer: a fresh machine's first sync doesn't re-upload everything.
    db = tmp_path / "fresh.db"
    init_db(db)
    be = LocalFolderBackend(tmp_path / "store")
    be.write_title("tv:79744", _rookie_doc())

    result = sync_all_cloud(be, db)
    assert result["error"] is None
    assert result["pulled"] == 3
    assert result["pushed"] == 0
    # A second sync is a no-op too.
    again = sync_all_cloud(be, db)
    assert (again["pulled"], again["pushed"]) == (0, 0)


def test_pull_skips_browse_only_doc(tmp_path):
    # A title that was only browsed on the other PC (no watch rows) stays out.
    db = tmp_path / "fresh.db"
    init_db(db)
    be = LocalFolderBackend(tmp_path / "store")
    be.write_title("movie:603", _doc(603, "The Matrix", "2026-12-01T10:00:00Z"))

    changed, errors, _remote = pull(be, db)
    assert (changed, errors) == (0, [])
    conn = _conn(db)
    assert conn.execute("SELECT COUNT(*) FROM titles").fetchone()[0] == 0
    conn.close()


def test_pull_creates_movie_title_with_movie_progress(tmp_path):
    db = tmp_path / "fresh.db"
    init_db(db)
    be = LocalFolderBackend(tmp_path / "store")
    be.write_title("movie:603", _doc(
        603, "The Matrix", "2026-12-01T10:00:00Z",
        watch=[_watch_entry(1000, 8000000, 0, "2026-12-01T11:00:00Z")]))

    changed, errors, _remote = pull(be, db)
    assert (changed, errors) == (2, [])
    conn = _conn(db)
    row = conn.execute("SELECT type, title FROM titles").fetchone()
    wp = conn.execute("SELECT type, season, episode FROM watch_progress").fetchone()
    conn.close()
    assert tuple(row) == ("movie", "The Matrix")
    assert tuple(wp) == ("movie", None, None)


def test_pull_created_title_without_name_gets_placeholder(tmp_path):
    db = tmp_path / "fresh.db"
    init_db(db)
    be = LocalFolderBackend(tmp_path / "store")
    doc = _rookie_doc()
    doc["title"]["title"] = None
    be.write_title("tv:79744", doc)

    _changed, errors, _remote = pull(be, db)
    assert errors == []
    conn = _conn(db)
    assert conn.execute("SELECT title FROM titles").fetchone()[0] == "#79744"
    conn.close()


def test_existing_title_still_lww_merges(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 79744, "tv", "The Rookie (local)", "2026-12-06 10:00:00")
    be = LocalFolderBackend(tmp_path / "store")
    be.write_title("tv:79744", _rookie_doc())  # older title, new episodes

    changed, errors, _remote = pull(be, db)
    assert errors == []
    assert changed == 2  # both episode rows; the local title is newer
    conn = _conn(db)
    titles = conn.execute("SELECT title FROM titles").fetchall()
    conn.close()
    assert [r["title"] for r in titles] == ["The Rookie (local)"]


def test_continue_watching_lists_synced_progress_on_fresh_db(tmp_path):
    from fastapi.testclient import TestClient
    from app.main import app

    db = tmp_path / "fresh.db"
    init_db(db)
    be = LocalFolderBackend(tmp_path / "store")
    be.write_title("tv:79744", _rookie_doc())
    pull(be, db)

    class MockTMDB:
        async def title(self, tmdb_id):  # untyped, movie-first: must not be used
            return {"title": "Susanna tutta panna", "_type": "movie"}

        async def title_typed(self, tmdb_id, media_type, need_imdb=True):
            return {"name": "The Rookie", "_type": media_type}

    with TestClient(app) as client:
        app.state.db_path = str(db)
        app.state.tmdb_client = MockTMDB()
        items = client.get("/watch").json()["items"]
    assert [(i["title_id"], i["title"], i["type"]) for i in items] == [
        (79744, "The Rookie", "tv")]


def test_run_full_sync_runs_one_at_a_time(tmp_path, monkeypatch):
    """Two callers at once: the second waits instead of syncing in parallel
    (v0.3.0 item 18)."""
    import threading
    import time
    from app import sync as sync_mod

    running, peak, calls = [0], [0], [0]
    gate = threading.Lock()

    def fake_sync(backend, db):
        with gate:
            running[0] += 1
            calls[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.2)
        with gate:
            running[0] -= 1
        return {"pushed": 0, "pulled": 0, "error": None}

    monkeypatch.setattr(sync_mod, "sync_all_cloud", fake_sync)
    threads = [threading.Thread(target=sync_mod.run_full_sync,
                                args=(None, "db", True)) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert calls[0] == 2 and peak[0] == 1


def test_run_full_sync_without_waiting_reports_busy(monkeypatch):
    import threading
    from app import sync as sync_mod

    started, release = threading.Event(), threading.Event()

    def slow_sync(backend, db):
        started.set()
        release.wait(5)
        return {"pushed": 0, "pulled": 0, "error": None}

    monkeypatch.setattr(sync_mod, "sync_all_cloud", slow_sync)
    t = threading.Thread(target=sync_mod.run_full_sync, args=(None, "db", True))
    t.start()
    started.wait(5)
    try:
        r = sync_mod.run_full_sync(None, "db", wait=False)
        assert r == {"pushed": 0, "pulled": 0, "error": sync_mod.BUSY}
    finally:
        release.set()
        t.join(5)


def test_loop_logs_failed_titles_but_not_clean_runs(caplog):
    """Review 2026-12-08 §9: per-title failures come back in the result's
    error, so the loop logs them; clean and busy ticks stay quiet."""
    import logging
    from app.main import _log_loop_sync
    from app.sync import BUSY

    with caplog.at_level(logging.INFO, logger="app.main"):
        _log_loop_sync({"pushed": 3, "pulled": 1, "error": None})
        _log_loop_sync({"pushed": 0, "pulled": 0, "error": BUSY})
        _log_loop_sync({"pushed": 2, "pulled": 0, "error": "push tv:5: quota"})
    lines = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert lines == ["sync (loop): pushed=2 pulled=0 error=push tv:5: quota"]


# ---------------------------------------------------------------------------
# A read that fails mid-pull (2026-12-09: one Drive ReadTimeout, then
# StopIteration for every later title, and 30 titles pushed unread)
# ---------------------------------------------------------------------------


class _TimeoutOnBackend(_RecordingBackend):
    """Reads of the keys in *fail* time out; the rest answer from docs."""

    def __init__(self, remote, fail):
        super().__init__(remote)
        self.fail = set(fail)

    def read_title(self, key):
        if key in self.fail:
            import httpx
            raise httpx.ReadTimeout("The read operation timed out")
        return super().read_title(key)


def test_a_timed_out_read_spoils_neither_later_reads_nor_their_docs(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    for tid in (1, 2, 3):
        _add_title(db, tid, "movie", f"Film {tid}", "2026-01-01 10:00:00")
        _add_watch(db, tid, "2026-01-01 11:00:00", position_ms=1000)
    # The other PC watched further in all three (newer remote docs).
    remote = {f"movie:{tid}": _doc(tid, f"Film {tid}", "2026-01-01T10:00:00Z", watch=[
        _watch_entry(5000, 9000, 0, "2026-01-05T11:00:00Z")]) for tid in (1, 2, 3)}
    be = _TimeoutOnBackend(remote, fail={"movie:1"})

    result = sync_all_cloud(be, db)

    assert "movie:1: ReadTimeout" in result["error"]
    assert "StopIteration" not in result["error"], "later reads still answer"
    assert result["pulled"] == 2, "films 2 and 3 merged"
    assert be.writes == [], "nothing pushed: 2 and 3 are older here, 1 wasn't read"
    conn = _conn(db)
    try:
        pos = dict(conn.execute("SELECT title_id, position_ms FROM watch_progress"))
    finally:
        conn.close()
    assert pos == {1: 1000, 2: 5000, 3: 5000}


def test_an_unread_title_is_not_pushed_even_when_newer_here(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 1, "movie", "Film 1", "2026-01-09 10:00:00")
    _add_watch(db, 1, "2026-01-01 09:00:00", position_ms=1000)
    be = _TimeoutOnBackend({"movie:1": _doc(1, "Film 1", "2026-01-01T10:00:00Z")},
                           fail={"movie:1"})
    result = sync_all_cloud(be, db)
    assert result["pushed"] == 0 and be.writes == []
    be.fail.clear()  # the next round reads it, and pushes
    assert sync_all_cloud(be, db)["pushed"] == 1


def test_a_corrupt_remote_doc_is_still_healed(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 1, "movie", "Film 1", "2026-01-01 10:00:00")
    _add_watch(db, 1, "2026-01-01 09:00:00", position_ms=1000)
    root = tmp_path / "remote"
    be = LocalFolderBackend(root)
    (root / "movies" / "1.json").write_text("{not json", encoding="utf-8")
    result = sync_all_cloud(be, db)
    assert "JSONDecodeError" in result["error"]
    assert result["pushed"] == 1
    assert be.read_title("movie:1")["title"]["title"] == "Film 1"


def test_nothing_is_pushed_when_the_listing_fails(tmp_path):
    db = tmp_path / "d.db"
    init_db(db)
    _add_title(db, 1, "movie", "Film 1", "2026-01-01 10:00:00")
    _add_watch(db, 1, "2026-01-01 09:00:00", position_ms=1000)

    class _NoListing(_RecordingBackend):
        def list_titles(self):
            import httpx
            raise httpx.ConnectTimeout("timed out")

    be = _NoListing()
    result = sync_all_cloud(be, db)
    assert "pull: ConnectTimeout" in result["error"]
    assert result["pushed"] == 0 and be.writes == []


def test_a_title_that_was_only_looked_at_isnt_pushed(tmp_path):
    """Moving over a card on Home saves the title for the offline library.
    Those were pushed too: 124 of the 186 docs on the user's Drive."""
    db = tmp_path / "d.db"
    init_db(db)
    for tid in (1, 2, 3, 4):
        _add_title(db, tid, "movie", f"Film {tid}", "2026-01-02 10:00:00")
    _add_title(db, 1, "tv", "Show with film 1's number", "2026-01-02 10:00:00")
    _add_watch(db, 1, "2026-01-01 09:00:00", position_ms=1000)
    conn = _conn(db)
    conn.execute("INSERT INTO continue_hidden VALUES (2, 'movie', '2026-01-02 10:00:00')")
    conn.execute("INSERT INTO season_layout VALUES (3, 'movie', 'tmdb', '2026-01-02 10:00:00')")
    conn.commit()
    conn.close()
    be = _RecordingBackend()
    sync_all_cloud(be, db)
    assert sorted(be.writes) == ["movie:1", "movie:2", "movie:3"]
