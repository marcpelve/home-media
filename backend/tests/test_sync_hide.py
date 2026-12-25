"""Synced "Remove from Continue Watching" (v0.3.0 item 22).

A hide is carried in the title's doc as an optional top-level "hidden_at"
(DOC_VERSION stays 1 so 0.2.x clients keep syncing). These tests cover the
doc, its data timestamp, the LWW merge into continue_hidden, an end-to-end
run between two DBs through LocalFolderBackend, and the push /watch/hide
schedules. Timestamps are explicit so the LWW direction is controlled.
"""

import asyncio
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import init_db
from app.routers import library as library_router
from app.storage import DOC_VERSION, LocalFolderBackend, doc_is_valid
from app.sync import (
    ProgressPusher,
    build_local_doc,
    doc_data_ts,
    leave_sync,
    pull,
    sync_all_cloud,
)

KEY = "tv:30"


def _db(tmp_path, name="a.db") -> str:
    """A DB with one show (tv 30) part-way through S1E2."""
    p = tmp_path / name
    init_db(p)
    conn = sqlite3.connect(p)
    conn.execute(
        "INSERT INTO titles (tmdb_id, type, title, updated_at) "
        "VALUES (30, 'tv', 'Show', '2026-12-01 09:00:00')"
    )
    conn.execute(
        "INSERT INTO watch_progress (title_id, type, season, episode, position_ms, "
        "duration_ms, completed, updated_at) VALUES (30, 'tv', 1, 2, 5000, 60000, 0, "
        "'2026-12-01 10:00:00')"
    )
    conn.commit()
    conn.close()
    return str(p)


def _hide(db, hidden_at) -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO continue_hidden (title_id, type, hidden_at) VALUES (30, 'tv', ?) "
        "ON CONFLICT(title_id, type) DO UPDATE SET hidden_at = excluded.hidden_at",
        (hidden_at,),
    )
    conn.commit()
    conn.close()


def _hidden(db):
    conn = sqlite3.connect(db)
    try:
        row = conn.execute(
            "SELECT hidden_at FROM continue_hidden WHERE title_id = 30 AND type = 'tv'"
        ).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


class _MockTMDB:
    async def title_typed(self, tmdb_id, media_type, need_imdb=True):
        # A show with episodes left, so tv 30 would be a card unless hidden.
        return {"name": "Show", "_type": media_type,
                "seasons": [{"season_number": 1, "episode_count": 10}],
                "last_episode_to_air": {"season_number": 1, "episode_number": 10}}


class _RecordingPusher:
    def __init__(self):
        self.keys = []

    def schedule(self, key):
        self.keys.append(key)


def _client(db, pusher=None) -> TestClient:
    # Just the library router: no lifespan, no network, no real pusher.
    app = FastAPI()
    app.state.db_path = db
    app.state.tmdb_client = _MockTMDB()
    if pusher is not None:
        app.state.pusher = pusher
    app.include_router(library_router.router)
    return TestClient(app)


def _cards(db):
    return {it["title_id"] for it in _client(db).get("/watch").json()["items"]}


# ---------------------------------------------------------------------------
# The doc
# ---------------------------------------------------------------------------


def test_doc_contains_hidden_at_after_a_hide(tmp_path):
    db = _db(tmp_path)
    assert "hidden_at" not in build_local_doc(db, KEY)
    _hide(db, "2026-12-02 10:00:00")
    doc = build_local_doc(db, KEY)
    assert doc["hidden_at"] == "2026-12-02 10:00:00"
    # Still a version 1 doc: 0.2.x clients reject any other version.
    assert doc["version"] == DOC_VERSION == 1
    assert doc_is_valid(doc)


def test_doc_hidden_at_is_normalised(tmp_path):
    db = _db(tmp_path)
    _hide(db, "2026-12-02T10:00:00Z")
    assert build_local_doc(db, KEY)["hidden_at"] == "2026-12-02 10:00:00"


def test_doc_data_ts_moves_forward_on_a_hide(tmp_path):
    db = _db(tmp_path)
    before = doc_data_ts(build_local_doc(db, KEY))
    assert before == "2026-12-01 10:00:00"
    _hide(db, "2026-12-02 10:00:00")
    assert doc_data_ts(build_local_doc(db, KEY)) == "2026-12-02 10:00:00" > before


def test_a_hide_alone_gets_pushed_by_full_sync(tmp_path):
    db = _db(tmp_path)
    be = LocalFolderBackend(tmp_path / "store")
    sync_all_cloud(be, db)
    assert sync_all_cloud(be, db)["pushed"] == 0  # unchanged
    _hide(db, "2026-12-02 10:00:00")
    assert sync_all_cloud(be, db)["pushed"] == 1
    assert be.read_title(KEY)["hidden_at"] == "2026-12-02 10:00:00"


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------


def _remote(tmp_path, db, hidden_at=None):
    """A store holding *db*'s doc for tv 30, with hidden_at set or removed."""
    be = LocalFolderBackend(tmp_path / "store")
    doc = build_local_doc(db, KEY)
    doc.pop("hidden_at", None)
    if hidden_at is not None:
        doc["hidden_at"] = hidden_at
    be.write_title(KEY, doc)
    return be


def test_merge_newer_hidden_at_creates_the_row(tmp_path):
    db = _db(tmp_path)
    be = _remote(tmp_path, db, hidden_at="2026-12-02 10:00:00")
    changed, errors, _ = pull(be, db)
    assert errors == [] and changed == 1
    assert _hidden(db) == "2026-12-02 10:00:00"


def test_merge_newer_hidden_at_updates_the_row_verbatim(tmp_path):
    db = _db(tmp_path)
    _hide(db, "2026-12-02 10:00:00")
    be = _remote(tmp_path, db, hidden_at="2026-12-03T11:00:00Z")
    changed, errors, _ = pull(be, db)
    assert errors == [] and changed == 1
    assert _hidden(db) == "2026-12-03 11:00:00"


def test_merge_older_hidden_at_leaves_the_row(tmp_path):
    db = _db(tmp_path)
    _hide(db, "2026-12-03 10:00:00")
    be = _remote(tmp_path, db, hidden_at="2026-12-02 10:00:00")
    changed, errors, _ = pull(be, db)
    assert errors == [] and changed == 0
    assert _hidden(db) == "2026-12-03 10:00:00"


def test_merge_same_hidden_at_changes_nothing(tmp_path):
    db = _db(tmp_path)
    _hide(db, "2026-12-02 10:00:00")
    be = _remote(tmp_path, db, hidden_at="2026-12-02 10:00:00")
    assert pull(be, db)[0] == 0


def test_old_format_doc_without_the_key_merges_fine(tmp_path):
    """A 0.2.x client's doc has no hidden_at: it merges as before and never
    deletes the local hide (sync never deletes)."""
    db = _db(tmp_path)
    _hide(db, "2026-12-02 10:00:00")
    be = _remote(tmp_path, db)  # no hidden_at
    doc = be.read_title(KEY)
    doc["watch"][0]["position_ms"] = 7000
    doc["watch"][0]["updated_at"] = "2026-12-01 11:00:00"
    be.write_title(KEY, doc)
    changed, errors, _ = pull(be, db)
    assert errors == [] and changed == 1  # the newer watch row only
    assert _hidden(db) == "2026-12-02 10:00:00"
    # And on a DB that never hid it, nothing is created.
    other = _db(tmp_path, "b.db")
    assert pull(be, other)[1] == []
    assert _hidden(other) is None


def test_malformed_hidden_at_is_never_stored(tmp_path):
    db = _db(tmp_path)
    be = _remote(tmp_path, db, hidden_at="")
    assert pull(be, db)[:2] == (0, [])
    doc = be.read_title(KEY)
    doc["hidden_at"] = 12345
    be.write_title(KEY, doc)
    changed, errors, _ = pull(be, db)
    # The title is skipped, and named (test_sync_odd_docs.py).
    assert changed == 0 and len(errors) == 1 and "hidden_at isn't text" in errors[0]
    assert _hidden(db) is None


def test_fresh_db_gets_title_progress_and_hide(tmp_path):
    a = _db(tmp_path)
    _hide(a, "2026-12-02 10:00:00")
    be = LocalFolderBackend(tmp_path / "store")
    sync_all_cloud(be, a)
    fresh = tmp_path / "fresh.db"
    init_db(fresh)
    pull(be, str(fresh))
    assert _hidden(str(fresh)) == "2026-12-02 10:00:00"
    assert _cards(str(fresh)) == set()


# ---------------------------------------------------------------------------
# End to end: two PCs, one store
# ---------------------------------------------------------------------------


def test_hide_and_rewatch_sync_between_two_pcs(tmp_path):
    a = _db(tmp_path, "a.db")
    b = tmp_path / "b.db"
    init_db(b)
    b = str(b)
    be = LocalFolderBackend(tmp_path / "store")
    sync_all_cloud(be, a)
    sync_all_cloud(be, b)
    assert _cards(a) == _cards(b) == {30}

    # Hide on A (the real endpoint), sync A, sync B: gone on both.
    assert _client(a).post("/watch/hide", json={"title_id": 30, "type": "tv"}).json() \
        == {"hidden": True}
    assert _cards(a) == set()
    assert sync_all_cloud(be, a)["pushed"] == 1
    sync_all_cloud(be, b)
    assert _hidden(b) == _hidden(a)
    assert _cards(b) == set()

    # A newer watch on B brings it back on both once synced.
    conn = sqlite3.connect(b)
    conn.execute(
        "UPDATE watch_progress SET position_ms = 9000, "
        "updated_at = datetime(?, '+1 minute') WHERE title_id = 30",
        (_hidden(b),),
    )
    conn.commit()
    conn.close()
    assert _cards(b) == {30}
    assert sync_all_cloud(be, b)["pushed"] == 1
    sync_all_cloud(be, a)
    assert _cards(a) == {30}
    # Nothing was deleted: the hide row stays, it's just older than the watch.
    assert _hidden(a) is not None and _hidden(b) is not None


# ---------------------------------------------------------------------------
# /watch/hide schedules a push
# ---------------------------------------------------------------------------


def test_hide_schedules_a_push(tmp_path):
    db = _db(tmp_path)
    pusher = _RecordingPusher()
    tc = _client(db, pusher)
    assert tc.post("/watch/hide", json={"title_id": 30, "type": "tv"}).json() \
        == {"hidden": True}
    assert pusher.keys == [KEY]
    # A bad type is rejected before anything is written or scheduled.
    assert tc.post("/watch/hide", json={"title_id": 30, "type": "x"}).status_code == 400
    assert pusher.keys == [KEY]


def test_hide_is_pushed_when_leaving_the_app(tmp_path):
    """Closing the app pushes only the pusher's keys (leave_sync): the key a
    hide schedules must carry the hide to the store."""
    db = _db(tmp_path)
    be = LocalFolderBackend(tmp_path / "store")

    async def run():
        pusher = ProgressPusher(db, lambda: be, delay_s=30.0)
        _client(db, pusher).post("/watch/hide", json={"title_id": 30, "type": "tv"})
        assert pusher.pending == {KEY}
        return await leave_sync(pusher)

    result = asyncio.run(run())
    assert result["pushed"] == 1 and result["error"] is None
    assert be.read_title(KEY)["hidden_at"] == _hidden(db)
