"""A doc on Drive that this version can't merge (v0.5.1).

One doc with an unexpected shape stopped the sync of every title, and a doc
from a newer version of the app would have been replaced by an older one.
Now the title is skipped and named, once, and its doc stays as it is.
"""
import copy
import json
import logging
import sqlite3

import pytest

from app.storage import LocalFolderBackend, doc_problem
from app.sync import ProgressPusher, UnreadableDoc, pull, push_title, sync_all_cloud
from tests.test_sync_changed_only import (_add_watch, _backend, _downloads, _position,
                                          _set_position, _sync, _two_pcs)
from tests.test_sync_two_docs import _docs, _episodes, _put

KEY, NAME = "tv:209867", "209867.json"


def _with(change):
    def make(doc):
        doc = copy.deepcopy(doc)
        change(doc)
        return doc
    return make


def _entry(**values):
    return _with(lambda d: d["watch"][0].update(values))


ODD = {
    "a list": lambda d: [],
    "null": lambda d: None,
    "text": lambda d: "Frieren",
    "title is text": _with(lambda d: d.update(title="Frieren")),
    "title's name is an object": _with(lambda d: d["title"].update(title={"en": "Frieren"})),
    "title's time is a number": _with(lambda d: d["title"].update(updated_at=1766000000)),
    "no tmdb_id": _with(lambda d: d.pop("tmdb_id")),
    "tmdb_id is text": _with(lambda d: d.update(tmdb_id="209867")),
    "unknown type": _with(lambda d: d.update(type="season")),
    "version is text": _with(lambda d: d.update(version="1")),
    "watch is an object": _with(lambda d: d.update(watch={"1x5": 1})),
    "a watch entry is text": _with(lambda d: d["watch"].append("S01E06")),
    "a watch entry's time is a number": _entry(updated_at=1766000000),
    "a watch entry's position is null": _entry(position_ms=None, updated_at="2026-12-20 00:00:00"),
    "a watch entry's position is text": _entry(position_ms="10:00"),
    "a watch entry's season is text": _entry(season="1"),
    "hidden_at is a number": _with(lambda d: d.update(hidden_at=1766000000)),
    "season_layout is text": _with(lambda d: d.update(season_layout="tmdb")),
    "season_layout's time is a number": _with(
        lambda d: d.update(season_layout={"choice": "tmdb", "chosen_at": 1766000000})),
    "a newer version": _with(lambda d: d.update(version=2, rating=9)),
    "a newer version with another shape": lambda d: {"version": 2, "id": 209867, "seen": []},
}


def _replace(drv, make, name=NAME):
    """Another program or app version writes the doc; returns its bytes."""
    f = next(f for f in drv.files.values() if f["name"] == name)
    f.update(content=json.dumps(make(json.loads(f["content"]))).encode(),
             modifiedTime=drv._mtime())
    return f["content"]


def _stored(drv, name=NAME):
    return [f["content"] for f in drv.files.values() if f["name"] == name]


def _last_error(db):
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute("SELECT last_error FROM sync_status").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize("name", ODD)
def test_an_odd_doc_only_skips_its_own_title(tmp_path, name):
    drv, a, b = _two_pcs(tmp_path)
    left = _replace(drv, ODD[name])
    # Changes to that title and to another one here, newer than anything.
    _set_position(b, 209867, 1_300_000, "2026-12-21 09:00:00")
    _set_position(b, 372058, 3_000_000, "2026-12-21 09:00:00")
    result, downloads = _sync(drv, b)
    assert result["error"].startswith(f"{KEY}: ") and "372058" not in result["error"]
    assert result["pushed"] == 1 and downloads == 1
    assert _docs(drv, "372058.json")[0]["watch"][0]["position_ms"] == 3_000_000
    assert _stored(drv) == [left]
    assert _position(b, 209867, 1, 5) == 1_300_000
    # Reported once, and not downloaded again while it's the same file. The
    # status in Settings keeps naming it.
    for _ in range(2):
        result, downloads = _sync(drv, b)
        assert result["error"] is None and downloads == 0
        assert KEY in _last_error(b)
    # The 30 s push and the one on closing leave it alone too.
    with pytest.raises(UnreadableDoc):
        push_title(_backend(drv), b, KEY)
    assert _stored(drv) == [left]


def test_a_doc_that_is_fine_again_is_merged_and_pushed(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    good = _docs(drv, NAME)[0]
    _replace(drv, ODD["a newer version"])
    _set_position(b, 209867, 1_300_000, "2026-12-21 09:00:00")
    assert "newer version of Home Media" in _sync(drv, b)[0]["error"]
    good["watch"].append(dict(good["watch"][0], episode=6))
    _replace(drv, lambda d: good)
    result, _ = _sync(drv, b)
    assert (result["pushed"], result["error"], _last_error(b)) == (1, None, None)
    assert _episodes(b, 209867) == [5, 6]
    assert _docs(drv, NAME)[0]["watch"][0]["position_ms"] == 1_300_000


def test_a_push_reports_a_newer_doc_once_and_stays_pending(tmp_path, caplog):
    import asyncio
    drv, a, b = _two_pcs(tmp_path)
    left = _replace(drv, ODD["a newer version"])

    async def run():
        pusher = ProgressPusher(b, lambda: _backend(drv), delay_s=60)
        for i in range(3):
            _set_position(b, 209867, 1_300_000 + i, f"2026-12-21 09:00:0{i}")
            pusher.schedule(KEY)
            await asyncio.sleep(0)
            assert await pusher.flush() == 0
        return pusher.unsynced

    with caplog.at_level(logging.WARNING, logger="app.sync"):
        assert asyncio.run(run()) == {KEY}
    assert caplog.text.count("newer version of Home Media") == 1
    assert _stored(drv) == [left]
    assert _sync(drv, b)[0]["error"] is None


def test_a_good_copy_next_to_an_odd_one_is_merged(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    shows = next(f["parent"] for f in drv.files.values() if f["name"] == NAME)
    more = _docs(drv, NAME)[0]
    more["watch"].append(dict(more["watch"][0], episode=6))
    _put(drv, NAME, more, parent=shows)
    _put(drv, NAME, ODD["a newer version"](more), parent=shows)
    before = _stored(drv)
    assert _sync(drv, b)[0]["pushed"] == 0
    assert _episodes(b, 209867) == [5, 6]
    assert _stored(drv) == before
    assert _sync(drv, b)[1] == 0


def test_a_title_that_failed_to_merge_isnt_pushed(tmp_path, monkeypatch):
    """This PC doesn't have what the doc holds, so its own doc would lose it."""
    from app import sync as sync_mod
    drv, a, b = _two_pcs(tmp_path)
    _add_watch(a, 209867, "2026-12-20 20:00:00", season=1, episode=6)
    _sync(drv, a)
    _set_position(b, 209867, 1_300_000, "2026-12-21 09:00:00")
    real = sync_mod._merge_doc

    def locked(conn, doc):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sync_mod, "_merge_doc", locked)
    result, _ = _sync(drv, b)
    assert "database is locked" in result["error"] and "push" not in result["error"]
    monkeypatch.setattr(sync_mod, "_merge_doc", real)
    _sync(drv, b)
    assert [w["episode"] for w in _docs(drv, NAME)[0]["watch"]] == [5, 6]


def test_the_local_folder_is_treated_the_same(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    be = LocalFolderBackend(tmp_path / "store")
    sync_all_cloud(be, a)
    newer = ODD["a newer version"](be.read_title(KEY))
    be.write_title(KEY, newer)
    _set_position(a, 209867, 1_300_000, "2026-12-21 09:00:00")
    assert KEY in sync_all_cloud(be, a)["error"]
    assert sync_all_cloud(be, a)["error"] is None
    with pytest.raises(UnreadableDoc):
        push_title(be, a, KEY)
    assert be.read_title(KEY) == newer


@pytest.mark.parametrize("change", [
    lambda d: d.pop("version"),
    lambda d: d.pop("title"),
    lambda d: d.pop("watch"),
    lambda d: d.update(watch=None),
    lambda d: d["watch"][0].pop("updated_at"),
    lambda d: d["watch"][0].pop("position_ms"),
    lambda d: d["watch"][0].update(position_ms=1234.5, completed=True),
    lambda d: d.update(rating=9),
    lambda d: d["watch"][0].update(rating=9),
])
def test_missing_and_unknown_fields_are_fine(tmp_path, change):
    drv, a, b = _two_pcs(tmp_path)
    doc = _with(change)(_docs(drv, NAME)[0])
    assert doc_problem(doc) is None
    _replace(drv, lambda d: doc)
    assert pull(_backend(drv), b)[1] == []
