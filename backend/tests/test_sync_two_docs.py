"""Two docs for one title on Drive, and pushes over the other PC's changes
(v0.4.4).

The user's Drive had two 1368337.json on 2026-12-23: the HTPC pushed The
Odyssey at 01:10:01 and again on closing at 01:10:33, and the first file was
still there afterwards (most likely Drive's listing didn't show it yet, so
the second push didn't delete it). The dev PC then read the older one until
01:29. The docs below are the two found on Drive.
"""
import json
import sqlite3
import time

import pytest

from app.storage import DriveBackend, WriteSkipped
from app.sync import _merge_doc, _conn, push_title, sync_all_cloud
from tests.test_storage_drive import FOLDER_MOVIES
from tests.test_sync_changed_only import (_add_watch, _backend, _downloads, _position,
                                          _set_position, _sync, _two_pcs)

KEY = "movie:1368337"


def _odyssey(position_ms, duration_ms, at, built):
    return {
        "key": KEY, "tmdb_id": 1368337, "type": "movie", "version": 1, "updated_at": built,
        "title": {"tmdb_id": 1368337, "type": "movie", "title": "The Odyssey", "year": 2026,
                  "imdb_id": "tt33764258", "overview": "", "genres": [], "poster_path": None,
                  "backdrop_path": None, "device": "Home-Marc",
                  "updated_at": "2026-12-23 06:24:14"},
        "watch": [{"season": None, "episode": None, "completed": 0, "completed_at": None,
                   "device": "Home-Marc", "duration_ms": duration_ms,
                   "position_ms": position_ms, "updated_at": at}],
    }


OLDER = _odyssey(5334120, 10606944, "2026-12-23 06:09:31", "2026-12-23T06:27:10Z")
NEWER = _odyssey(5355851, 10355766, "2026-12-23 06:10:27", "2026-12-23T06:29:30Z")


def _put(drv, name, doc, parent=FOLDER_MOVIES):
    content = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
    fid = drv._next_id()
    drv.files[fid] = {"name": name, "mimeType": "application/json", "parent": parent,
                      "content": content, "modifiedTime": drv._mtime()}
    return fid


def _docs(drv, name):
    return [json.loads(f["content"]) for f in drv.files.values() if f["name"] == name]


def _episodes(db, tmdb_id):
    conn = sqlite3.connect(str(db))
    try:
        return [r[0] for r in conn.execute(
            "SELECT episode FROM watch_progress WHERE title_id = ? ORDER BY episode", (tmdb_id,))]
    finally:
        conn.close()


@pytest.mark.parametrize("docs", [(OLDER, NEWER), (NEWER, OLDER)])
def test_a_sync_merges_two_docs_into_one(tmp_path, docs):
    """Whichever file is the newer one on Drive, the newest progress wins."""
    drv, a, b = _two_pcs(tmp_path)
    for d in docs:
        _put(drv, "1368337.json", d)
    result, _ = _sync(drv, b)
    assert result["error"] is None and result["pushed"] == 1
    assert _position(b, 1368337) == 5355851
    left = _docs(drv, "1368337.json")
    assert len(left) == 1 and left[0]["watch"][0]["position_ms"] == 5355851
    # Settled: nothing to do next time, and the other PC gets it.
    assert _sync(drv, b) == ({"pushed": 0, "pulled": 0, "error": None, "read": 0,
                              "skipped": 4}, 0)
    _sync(drv, a)
    assert _position(a, 1368337) == 5355851


def test_two_docs_with_different_episodes_keep_both(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    shows = next(f["parent"] for f in drv.files.values() if f["name"] == "209867.json")
    other = json.loads(json.dumps(_docs(drv, "209867.json")[0]))
    other["watch"] = [dict(other["watch"][0], episode=6, updated_at="2026-12-02 20:00:00")]
    _put(drv, "209867.json", other, parent=shows)
    _sync(drv, b)
    assert _episodes(b, 209867) == [5, 6]
    left = _docs(drv, "209867.json")
    assert len(left) == 1 and sorted(w["episode"] for w in left[0]["watch"]) == [5, 6]


def test_a_push_replaces_our_last_file_even_when_the_listing_lags(tmp_path):
    """The cause: two pushes 30 s apart, the first one's file not listed yet."""
    drv, a, b = _two_pcs(tmp_path)
    _set_position(a, 372058, 1_000_000, "2026-12-23 06:09:31")
    push_title(_backend(drv), a, "movie:372058")
    drv.unlisted = {fid for fid, f in drv.files.items() if f["name"] == "372058.json"}
    _set_position(a, 372058, 1_100_000, "2026-12-23 06:10:27")
    push_title(_backend(drv), a, "movie:372058")
    left = _docs(drv, "372058.json")
    assert len(left) == 1 and left[0]["watch"][0]["position_ms"] == 1_100_000


def test_a_push_keeps_an_episode_the_other_pc_just_pushed(tmp_path):
    """A pushes S1E6, then B, which hasn't synced since, pushes S1E7. B's
    push used to replace the doc: E6 was gone from Drive and never got to B."""
    drv, a, b = _two_pcs(tmp_path)
    _add_watch(a, 209867, "2026-12-02 20:00:00", season=1, episode=6)
    push_title(_backend(drv), a, "tv:209867")
    _add_watch(b, 209867, "2026-12-02 21:00:00", season=1, episode=7)
    push_title(_backend(drv), b, "tv:209867")
    left = _docs(drv, "209867.json")
    assert len(left) == 1 and sorted(w["episode"] for w in left[0]["watch"]) == [5, 6, 7]
    _sync(drv, a)
    assert _episodes(a, 209867) == _episodes(b, 209867) == [5, 6, 7]


def test_a_push_with_nothing_new_on_drive_reads_nothing(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    for i in range(3):
        _set_position(b, 209867, 1_300_000 + i, f"2026-12-02 09:00:0{i}")
        before = len(drv.requests)
        push_title(_backend(drv), b, "tv:209867")
        assert _downloads(drv, before) == 0


def test_a_doc_written_while_we_push_isnt_deleted(tmp_path, monkeypatch):
    """A's push lands between B's listing and B's write: both docs stay, and
    the next sync merges them."""
    drv, a, b = _two_pcs(tmp_path)
    _add_watch(a, 209867, "2026-12-02 20:00:00", season=1, episode=6)
    _add_watch(b, 209867, "2026-12-02 21:00:00", season=1, episode=7)
    real, raced = DriveBackend.write_title, []

    def race(self, key, data, **kw):
        if not raced:
            raced.append(key)
            push_title(_backend(drv), a, "tv:209867")
            self._files_cache.clear()  # B's own write lists the folder afresh
        return real(self, key, data, **kw)

    monkeypatch.setattr(DriveBackend, "write_title", race)
    push_title(_backend(drv), b, "tv:209867")
    assert len(_docs(drv, "209867.json")) == 2
    _sync(drv, b)
    _sync(drv, a)
    assert len(_docs(drv, "209867.json")) == 1
    assert _episodes(a, 209867) == _episodes(b, 209867) == [5, 6, 7]


def test_a_push_that_cant_read_the_newer_doc_changes_nothing(tmp_path, monkeypatch):
    drv, a, b = _two_pcs(tmp_path)
    _add_watch(a, 209867, "2026-12-02 20:00:00", season=1, episode=6)
    push_title(_backend(drv), a, "tv:209867")
    _add_watch(b, 209867, "2026-12-02 21:00:00", season=1, episode=7)
    before = _docs(drv, "209867.json")

    def down(self, file_id):
        raise RuntimeError("Drive API 503: unavailable")

    monkeypatch.setattr(DriveBackend, "_read_file", down)
    with pytest.raises(RuntimeError):
        push_title(_backend(drv), b, "tv:209867")
    assert _docs(drv, "209867.json") == before


def test_a_corrupt_copy_doesnt_hide_the_good_one(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _put(drv, "1368337.json", NEWER)
    _put(drv, "1368337.json", b"")
    result, _ = _sync(drv, b)
    assert result["error"] is None
    assert _position(b, 1368337) == 5355851
    assert len(_docs(drv, "1368337.json")) == 1


def test_a_corrupt_doc_is_still_healed_by_a_push(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    fid = next(i for i, f in drv.files.items() if f["name"] == "372058.json")
    drv.files[fid].update(content=b"{", modifiedTime=drv._mtime())
    assert push_title(_backend(drv), b, "movie:372058") is True
    assert len(_docs(drv, "372058.json")) == 1


def test_two_docs_for_a_title_only_browsed_are_read_once(tmp_path):
    """No progress, so this PC has no such title and pushes nothing."""
    drv, a, b = _two_pcs(tmp_path)
    for d in (OLDER, NEWER):
        _put(drv, "1368337.json", dict(d, watch=[]))
    assert _sync(drv, b)[1] == 2
    result, downloads = _sync(drv, b)
    assert downloads == 0 and result["pushed"] == 0


def test_closing_leaves_time_for_every_delete(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    for d in (OLDER, NEWER):
        _put(drv, "1368337.json", d)
    conn = _conn(b)
    _merge_doc(conn, NEWER)
    conn.commit()
    conn.close()
    be = _backend(drv)
    be._write_reserve_s = 6.0
    with pytest.raises(WriteSkipped):  # 9 s needed: POST, PUT and a second delete
        push_title(be, b, KEY, deadline=time.monotonic() + 8.0)
    assert len(_docs(drv, "1368337.json")) == 2
    push_title(be, b, KEY, deadline=time.monotonic() + 60.0)
    assert len(_docs(drv, "1368337.json")) == 1


def test_sync_all_cloud_logs_the_titles_it_merges(tmp_path, caplog):
    drv, a, b = _two_pcs(tmp_path)
    for d in (OLDER, NEWER):
        _put(drv, "1368337.json", d)
    with caplog.at_level("INFO", logger="app.sync"):
        sync_all_cloud(_backend(drv), b)
    assert "more than one doc on Drive for movie:1368337" in caplog.text
