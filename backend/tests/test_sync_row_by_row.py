"""What a sync pushes is decided row by row (v0.5.1).

It was one newest time per title: PC A watched an episode offline at 20:00
and was closed, PC B pushed a later one of the same show at 21:00, and after
A's next sync Drive and B never got A's episode, with 0 pending on A.
"""
import json
import random
import sqlite3

import httpx
import pytest

from app.db import init_db
from app.storage import DriveBackend
from app.sync import pending_push_count, push_title, sync_all_cloud
from tests.test_storage_drive import InMemoryDrive
from tests.test_sync_changed_only import (_add_title, _add_watch, _backend, _downloads,
                                          _set_position, _sync, _two_pcs)
from tests.test_sync_two_docs import _docs, _episodes

KEY, NAME = "tv:209867", "209867.json"


def _run(db, sql, *args):
    conn = sqlite3.connect(str(db))
    try:
        rows = conn.execute(sql, args).fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


def _state(db):
    """Everything that syncs, times in one form."""
    norm = "replace(replace({}, 'T', ' '), 'Z', '')"
    return [
        _run(db, "SELECT title_id, type, season, episode, position_ms, completed, "
                 f"{norm.format('updated_at')} FROM watch_progress ORDER BY 1, 2, 3, 4"),
        _run(db, f"SELECT title_id, type, {norm.format('hidden_at')} "
                 "FROM continue_hidden ORDER BY 1, 2"),
        _run(db, f"SELECT title_id, type, choice, {norm.format('chosen_at')} "
                 "FROM season_layout ORDER BY 1, 2"),
    ]


def _requests(drv, db):
    before = len(drv.requests)
    result = sync_all_cloud(_backend(drv), db)
    return result, drv.requests[before:]


def _assert_settled(drv, *dbs):
    """Syncing in turn changes nothing, and costs what a sync without
    changes always did: find the two folders and list them."""
    for db in dbs * 2:
        result, requests = _requests(drv, db)
        assert (result["pushed"], result["pulled"], result["error"]) == (0, 0, None)
        assert requests == [("GET", "/drive/v3/files")] * 4
        assert pending_push_count(db) == 0


# --- an older change, made while the other PC pushed a newer one --------------

def _episode(db):
    _add_watch(db, 209867, "2026-12-10 20:00:00", season=1, episode=4, completed=1)


def _hide(db):
    _run(db, "INSERT INTO continue_hidden VALUES (209867, 'tv', '2026-12-10 20:00:00')")


def _layout(db):
    _run(db, "INSERT INTO season_layout VALUES (209867, 'tv', 'tmdb', '2026-12-10 20:00:00')")


def _further(db):
    _set_position(db, 209867, 1_100_000, "2026-12-10 20:00:00")


@pytest.mark.parametrize("change", [_episode, _hide, _layout, _further])
def test_an_older_offline_change_reaches_drive_and_the_other_pc(tmp_path, change):
    drv, a, b = _two_pcs(tmp_path)
    change(a)  # offline, and the app closed: only in A's database
    _add_watch(b, 209867, "2026-12-10 21:00:00", season=1, episode=9)
    push_title(_backend(drv), b, KEY)
    assert _sync(drv, a)[0]["pushed"] == 1
    _sync(drv, b)
    assert _state(a) == _state(b)
    assert _episodes(b, 209867) == ([4, 5, 9] if change is _episode else [5, 9])
    assert len(_docs(drv, NAME)) == 1
    _assert_settled(drv, a, b)


def test_a_change_on_a_slow_clock_after_the_merge_is_pushed(tmp_path):
    """A has merged B's 21:00 episode, then saves one at 20:58: its clock is
    a few minutes behind. The doc isn't downloaded for that."""
    drv, a, b = _two_pcs(tmp_path)
    _add_watch(b, 209867, "2026-12-10 21:00:00", season=1, episode=9)
    _sync(drv, b)
    _sync(drv, a)
    _add_watch(a, 209867, "2026-12-10 20:58:00", season=1, episode=4)
    result, downloads = _sync(drv, a)
    assert (result["pushed"], downloads) == (1, 0)
    _sync(drv, b)
    assert _episodes(b, 209867) == [4, 5, 9]
    _assert_settled(drv, a, b)


def test_a_push_that_failed_is_still_found_after_a_restart(tmp_path, monkeypatch):
    drv, a, b = _two_pcs(tmp_path)
    _episode(a)
    _add_watch(b, 209867, "2026-12-10 21:00:00", season=1, episode=9)
    push_title(_backend(drv), b, KEY)
    with monkeypatch.context() as mp:
        def full(self, meta, content):
            raise RuntimeError("Drive API 403: quota")
        mp.setattr(DriveBackend, "_resumable_create", full)
        result, _ = _sync(drv, a)  # merges B's doc, and can't push
        assert result["pushed"] == 0 and pending_push_count(a) == 1
    result, downloads = _sync(drv, a)
    assert (result["pushed"], downloads) == (1, 0)
    _sync(drv, b)
    assert _episodes(b, 209867) == [4, 5, 9]


# --- the first sync after the update ------------------------------------------

def _as_v050(db):
    """The table as v0.5.0 made it, with what it had recorded."""
    rows = _run(db, "SELECT scope, key, version, data_ts FROM remote_seen")
    _run(db, "DROP TABLE remote_seen")
    _run(db, "CREATE TABLE remote_seen (scope TEXT NOT NULL, key TEXT NOT NULL, "
             "version TEXT NOT NULL, data_ts TEXT NOT NULL, PRIMARY KEY (scope, key))")
    for row in rows:
        _run(db, "INSERT INTO remote_seen VALUES (?, ?, ?, ?)", *row)


def test_the_first_sync_after_the_update_compares_everything_once(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _add_watch(b, 209867, "2026-12-10 21:00:00", season=1, episode=9)
    _sync(drv, b)
    _sync(drv, a)
    # Missing on Drive since v0.5.0, on both PCs.
    _add_watch(a, 209867, "2026-12-09 20:00:00", season=1, episode=4)
    _add_watch(b, 209867, "2026-12-09 21:00:00", season=1, episode=6)
    for db in (a, b):
        _as_v050(db)
        init_db(db)
    result, downloads = _sync(drv, a)
    assert (result["pushed"], downloads, result["read"]) == (1, 3, 3)
    assert _sync(drv, a)[1] == 0
    result, downloads = _sync(drv, b)
    assert (result["pushed"], downloads) == (1, 3)
    _sync(drv, a)
    assert _episodes(a, 209867) == _episodes(b, 209867) == [4, 5, 6, 9]
    # Once: a restart (init_db again) reads nothing.
    init_db(a)
    _assert_settled(drv, a, b)


def test_a_doc_that_timed_out_in_that_sync_is_compared_in_the_next(tmp_path, monkeypatch):
    drv, a, b = _two_pcs(tmp_path)
    _add_watch(a, 209867, "2026-11-01 20:00:00", season=1, episode=4)
    _as_v050(a)
    init_db(a)
    real = DriveBackend.read_copies

    def flaky(self, key, **kw):
        if key == KEY:
            raise httpx.ReadTimeout("The read operation timed out")
        return real(self, key, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(DriveBackend, "read_copies", flaky)
        assert _sync(drv, a)[0]["pushed"] == 0
    result, downloads = _sync(drv, a)
    assert (result["pushed"], downloads) == (1, 1)
    _assert_settled(drv, a)


def test_the_30s_push_before_that_sync_keeps_what_drive_has(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _as_v050(a)
    init_db(a)
    _run(a, "DELETE FROM watch_progress WHERE title_id = 209867")
    _add_watch(a, 209867, "2026-12-10 20:00:00", season=1, episode=6)
    push_title(_backend(drv), a, KEY)
    assert sorted(w["episode"] for w in _docs(drv, NAME)[0]["watch"]) == [5, 6]


def test_going_back_to_v050_and_forward_again(tmp_path):
    """v0.5.0 updates the version and leaves the row times: they don't
    belong to that doc, so it's read again."""
    drv, a, b = _two_pcs(tmp_path)
    fid, f = next((i, f) for i, f in drv.files.items() if f["name"] == NAME)
    f["modifiedTime"] = "x"
    _run(a, "UPDATE remote_seen SET version = ? WHERE key = ?", f"{fid}@x", KEY)
    assert _sync(drv, a)[1] == 1
    assert _sync(drv, a)[1] == 0


# --- no back and forth ---------------------------------------------------------

@pytest.mark.parametrize("other", [
    {"position_ms": 1_000_001},
    {"position_ms": 1_000_000.4},
    {"completed": 1, "completed_at": "2026-12-20T20:00:00Z"},
    {"updated_at": "2026-12-20T20:00:00Z", "position_ms": 5},
    {"rating": 9},
])
def test_equal_times_with_other_values_settle(tmp_path, other):
    drv, a, b = _two_pcs(tmp_path)
    for db in (a, b):
        _set_position(db, 209867, 1_000_000, "2026-12-20 20:00:00")
    f = next(f for f in drv.files.values() if f["name"] == NAME)
    doc = json.loads(f["content"])
    doc["watch"][0].update({"position_ms": 1_000_000, "updated_at": "2026-12-20 20:00:00"})
    doc["watch"][0].update(other)
    doc["rating"] = 9
    f.update(content=json.dumps(doc).encode(), modifiedTime=drv._mtime())
    left = f["content"]
    for db in (a, b):
        assert _sync(drv, db)[0]["pushed"] == 0
    _assert_settled(drv, a, b)
    assert f["content"] == left


def test_rows_without_a_time_settle(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _run(a, "UPDATE titles SET updated_at = NULL WHERE tmdb_id = 209867")
    _add_watch(a, 209867, None, season=1, episode=1)
    _add_watch(b, 209867, "", season=1, episode=1, position_ms=5)
    assert _sync(drv, a)[0]["pushed"] == 1
    _sync(drv, b)
    _assert_settled(drv, a, b)


@pytest.mark.parametrize("seed", range(8))
def test_two_pcs_changing_things_offline_end_up_equal(tmp_path, seed):
    """Random changes on both PCs, with clocks minutes apart, pushes that
    don't happen and Drive failing now and then."""
    rnd = random.Random(seed)
    drv = InMemoryDrive()
    pcs = [tmp_path / "a.db", tmp_path / "b.db"]
    for db in pcs:
        init_db(db)
        for tid in (1, 2, 3):
            _add_title(db, tid, "tv", f"Show {tid}", "2026-12-01 10:00:00")
    second = 0
    for step in range(60):
        n = rnd.randrange(2)
        db, tid = pcs[n], rnd.randint(1, 3)
        second += 7
        # B's clock is 5 minutes behind. No two saves share a time.
        at = _run(db, "SELECT datetime('2026-12-20 20:00:00', ?)",
                  f"{second - 300 * n + n} seconds")[0][0]
        kind = rnd.choice(["watch", "watch", "watch", "hide", "layout"])
        if kind == "watch":
            ep = rnd.randint(1, 5)
            _run(db, "DELETE FROM watch_progress WHERE title_id = ? AND episode = ? "
                     "AND updated_at < ?", tid, ep, at)
            if not _run(db, "SELECT 1 FROM watch_progress WHERE title_id = ? AND episode = ?",
                        tid, ep):
                _add_watch(db, tid, at, season=1, episode=ep, position_ms=step)
        elif kind == "hide":
            _run(db, "INSERT INTO continue_hidden VALUES (?, 'tv', ?) ON CONFLICT DO UPDATE "
                     "SET hidden_at = MAX(hidden_at, excluded.hidden_at)", tid, at)
        else:
            _run(db, "INSERT INTO season_layout VALUES (?, 'tv', ?, ?) ON CONFLICT DO UPDATE "
                     "SET choice = excluded.choice, chosen_at = excluded.chosen_at "
                     "WHERE excluded.chosen_at > chosen_at", tid, f"group:{step}", at)
        do = rnd.random()
        if do < 0.2:
            push_title(_backend(drv), db, f"tv:{tid}")
        elif do < 0.4:
            sync_all_cloud(_backend(drv), db)
        elif do < 0.6:
            down = random.Random(step)

            def handler(request):
                if down.random() < 0.3:
                    return httpx.Response(503, text="unavailable")
                return drv.handler(request)

            be = _backend(drv)
            for name in ("client", "upload_client"):
                old = getattr(be, name)
                setattr(be, name, httpx.Client(base_url=old.base_url,
                                               transport=httpx.MockTransport(handler)))
            sync_all_cloud(be, db)
    for db in (*pcs, *pcs):
        assert _sync(drv, db)[0]["error"] is None
    assert _state(pcs[0]) == _state(pcs[1])
    assert _state(pcs[0])[0], "something was watched"
    _assert_settled(drv, *pcs)
    assert len({f["name"] for f in drv.files.values()}) == len(drv.files)


# --- the pending count ---------------------------------------------------------

def test_a_row_from_the_future_isnt_pending_once_drive_has_it(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _run(a, "INSERT INTO settings (key, value) VALUES ('device_id', 'dev-pc')")
    _run(a, "UPDATE watch_progress SET device = 'dev-pc', updated_at = '2031-01-01 00:00:01' "
            "WHERE title_id = 209867")
    assert pending_push_count(a) == 1
    _sync(drv, a)
    assert pending_push_count(a) == 0
