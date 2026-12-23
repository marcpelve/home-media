"""The full sync downloads only the Drive docs that changed (v0.4.3).

It used to read every title's doc on every run (every 5 minutes, at
launch and on Sync now). Now a doc whose version (file id + modifiedTime
from the listing) is the one this PC last read and merged is skipped, and
the data timestamp stored with it decides whether to push. Two PCs share
the in-memory Drive from test_storage_drive, through real DriveBackends,
one per sync as the app builds them.
"""

from __future__ import annotations

import sqlite3

import httpx

from app.db import init_db
from app.storage import DriveBackend
from app.sync import push_title, sync_all_cloud
from tests.test_storage_drive import (BASE_URL, ROOT, TOKEN, UPLOAD_BASE_URL,
                                      InMemoryDrive)
from tests.test_sync_cloud import _add_title, _add_watch


def _backend(drv: InMemoryDrive) -> DriveBackend:
    transport = httpx.MockTransport(drv.handler)
    return DriveBackend(
        TOKEN, ROOT,
        client=httpx.Client(base_url=BASE_URL, transport=transport),
        upload_client=httpx.Client(base_url=UPLOAD_BASE_URL, transport=transport))


def _downloads(drv: InMemoryDrive, since: int) -> int:
    """Doc downloads (GET /files/<id>?alt=media) since request number *since*."""
    return sum(1 for m, p in drv.requests[since:]
               if m == "GET" and p.rsplit("/", 1)[-1].startswith("file-"))


def _sync(drv: InMemoryDrive, db) -> tuple[dict, int]:
    before = len(drv.requests)
    result = sync_all_cloud(_backend(drv), db)
    return result, _downloads(drv, before)


def _position(db, tmdb_id, season=None, episode=None) -> int:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute(
            "SELECT position_ms FROM watch_progress WHERE title_id = ? AND "
            "COALESCE(season, -1) = ? AND COALESCE(episode, -1) = ?",
            (tmdb_id, -1 if season is None else season,
             -1 if episode is None else episode)).fetchone()[0]
    finally:
        conn.close()


def _set_position(db, tmdb_id, position_ms, updated_at) -> None:
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("UPDATE watch_progress SET position_ms = ?, updated_at = ? "
                     "WHERE title_id = ?", (position_ms, updated_at, tmdb_id))
        conn.commit()
    finally:
        conn.close()


def _two_pcs(tmp_path):
    """PC A has watched three titles and synced them; PC B has synced once."""
    drv = InMemoryDrive()
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    init_db(a)
    init_db(b)
    # Real titles from the dev PC's library: The Rookie, Frieren, Your Name.
    _add_title(a, 79744, "tv", "The Rookie", "2026-12-01 10:00:00")
    _add_watch(a, 79744, "2026-12-01 10:00:00", season=7, episode=3,
               position_ms=600_000, duration_ms=2_580_000)
    _add_title(a, 209867, "tv", "Frieren: Beyond Journey's End", "2026-12-01 10:00:00")
    _add_watch(a, 209867, "2026-12-01 10:00:00", season=1, episode=5,
               position_ms=300_000, duration_ms=1_440_000)
    _add_title(a, 372058, "movie", "Your Name.", "2026-12-01 10:00:00")
    _add_watch(a, 372058, "2026-12-01 10:00:00", position_ms=900_000,
               duration_ms=6_360_000)
    first_a, _ = _sync(drv, a)
    assert first_a["pushed"] == 3
    first_b, downloads = _sync(drv, b)
    assert downloads == 3 and first_b["read"] == 3 and first_b["skipped"] == 0
    return drv, a, b


def test_unchanged_docs_arent_downloaded_again(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    result, downloads = _sync(drv, b)
    assert downloads == 0
    assert result == {"pushed": 0, "pulled": 0, "error": None,
                      "read": 0, "skipped": 3}


def test_a_doc_the_other_pc_changed_is_downloaded_and_merged(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _set_position(a, 209867, 1_200_000, "2026-12-02 09:00:00")
    assert _sync(drv, a)[0]["pushed"] == 1
    result, downloads = _sync(drv, b)
    assert downloads == 1
    assert result["read"] == 1 and result["skipped"] == 2
    assert _position(b, 209867, 1, 5) == 1_200_000


def test_a_title_changed_here_is_pushed_without_downloading_it(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _set_position(b, 79744, 1_500_000, "2026-12-02 09:00:00")
    result, downloads = _sync(drv, b)
    assert downloads == 0
    assert result["pushed"] == 1
    # PC A gets it.
    _sync(drv, a)
    assert _position(a, 79744, 7, 3) == 1_500_000
    # Our own push made a new file; its version was recorded, so it isn't
    # downloaded (it was read once more before v0.4.4).
    result, downloads = _sync(drv, b)
    assert downloads == 0 and result["skipped"] == 3


def test_a_different_folder_reads_everything_again(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    be = _backend(drv)
    be.seen_scope = "drive:another-folder"  # as after a new HomeMedia folder
    before = len(drv.requests)
    result = sync_all_cloud(be, b)
    assert _downloads(drv, before) == 3
    assert result["read"] == 3 and result["skipped"] == 0
    conn = sqlite3.connect(str(b))
    try:
        scopes = {r[0] for r in conn.execute("SELECT scope FROM remote_seen")}
    finally:
        conn.close()
    assert scopes == {"drive:another-folder"}


def test_a_doc_that_failed_to_merge_is_read_again(tmp_path, monkeypatch):
    drv, a, b = _two_pcs(tmp_path)
    _set_position(a, 372058, 3_000_000, "2026-12-02 09:00:00")
    _sync(drv, a)
    from app import sync as sync_mod
    real = sync_mod._merge_doc

    def flaky(conn, doc):
        if doc.get("tmdb_id") == 372058:
            raise sqlite3.OperationalError("database is locked")
        return real(conn, doc)

    monkeypatch.setattr(sync_mod, "_merge_doc", flaky)
    first, downloads = _sync(drv, b)
    assert downloads == 1 and "database is locked" in first["error"]
    monkeypatch.setattr(sync_mod, "_merge_doc", real)
    second, downloads = _sync(drv, b)
    assert downloads == 1
    assert _position(b, 372058) == 3_000_000


# --- our own pushes aren't downloaded again (v0.4.4) --------------------------

def test_the_30s_push_isnt_downloaded_by_the_next_sync(tmp_path):
    """backend.log 2026-12-19: an episode ended, the pusher wrote its title,
    and the next sync downloaded it again."""
    drv, a, b = _two_pcs(tmp_path)
    _set_position(b, 209867, 1_300_000, "2026-12-02 09:00:00")
    assert push_title(_backend(drv), b, "tv:209867") is True
    result, downloads = _sync(drv, b)
    assert downloads == 0
    assert result["pushed"] == 0 and result["skipped"] == 3


def test_the_other_pcs_change_after_our_push_is_still_read(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _set_position(b, 209867, 1_300_000, "2026-12-02 09:00:00")
    push_title(_backend(drv), b, "tv:209867")
    _sync(drv, a)
    _set_position(a, 209867, 1_400_000, "2026-12-02 10:00:00")
    push_title(_backend(drv), a, "tv:209867")
    result, downloads = _sync(drv, b)
    assert downloads == 1 and result["read"] == 1
    assert _position(b, 209867, 1, 5) == 1_400_000


def test_a_change_here_after_our_push_is_still_pushed(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _set_position(b, 209867, 1_300_000, "2026-12-02 09:00:00")
    push_title(_backend(drv), b, "tv:209867")
    _set_position(b, 209867, 1_350_000, "2026-12-02 09:05:00")
    assert _sync(drv, b)[0]["pushed"] == 1
    _sync(drv, a)
    assert _position(a, 209867, 1, 5) == 1_350_000


def test_a_push_without_a_version_in_the_answer_is_read_once(tmp_path, monkeypatch):
    drv, a, b = _two_pcs(tmp_path)
    real = DriveBackend._resumable_create
    monkeypatch.setattr(DriveBackend, "_resumable_create",
                        lambda self, meta, content: {"id": real(self, meta, content)["id"]})
    _set_position(b, 209867, 1_300_000, "2026-12-02 09:00:00")
    assert push_title(_backend(drv), b, "tv:209867") is True
    assert _sync(drv, b)[1] == 1
    assert _sync(drv, b)[1] == 0


def test_a_push_succeeds_when_its_version_cant_be_recorded(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    conn = sqlite3.connect(str(b))
    conn.execute("DROP TABLE remote_seen")
    conn.commit()
    conn.close()
    _set_position(b, 209867, 1_300_000, "2026-12-02 09:00:00")
    assert push_title(_backend(drv), b, "tv:209867") is True
    assert _sync(drv, b)[0]["error"] is None
