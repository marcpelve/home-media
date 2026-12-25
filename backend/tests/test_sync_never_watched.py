"""A hide or a season layout for a show nobody has watched (v0.5.1).

A new PC skipped such a doc, and its first push of that show then removed the
hide and the layout from Drive.
"""
import pytest

from app.db import init_db
from app.sync import push_title
from tests.test_sync_changed_only import _add_title, _add_watch, _backend, _sync, _two_pcs
from tests.test_sync_row_by_row import _assert_settled, _run, _state
from tests.test_sync_two_docs import _docs

# One Piece, from the survey of anime season layouts.
TID, KEY, NAME = 37854, "tv:37854", "37854.json"


def _choose(db, at="2026-12-20 20:00:00"):
    _add_title(db, TID, "tv", "One Piece", "2026-12-01 10:00:00")
    _run(db, "INSERT INTO continue_hidden VALUES (?, 'tv', ?)", TID, at)
    _run(db, "INSERT INTO season_layout VALUES (?, 'tv', 'tmdb', ?)", TID, at)


def _new_pc(tmp_path):
    db = tmp_path / "new.db"
    init_db(db)
    return db


def test_they_reach_a_new_pc(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _choose(a)
    _sync(drv, a)
    new = _new_pc(tmp_path)
    assert _sync(drv, new)[0]["pushed"] == 0
    assert _state(new) == _state(a)
    assert _run(new, "SELECT title, updated_at FROM titles WHERE tmdb_id = ?", TID) == [
        ("One Piece", "2026-12-01 10:00:00")]
    _assert_settled(drv, a, new)


@pytest.mark.parametrize("by", ["push", "sync"])
def test_a_pc_that_skipped_the_doc_doesnt_remove_them(tmp_path, by):
    """The new PC read the doc with an earlier version, which recorded it as
    merged; then an episode is watched there."""
    drv, a, b = _two_pcs(tmp_path)
    _choose(a)
    _sync(drv, a)
    new = _new_pc(tmp_path)
    _sync(drv, new)
    for table, column in (("titles", "tmdb_id"), ("continue_hidden", "title_id"),
                          ("season_layout", "title_id")):
        _run(new, f"DELETE FROM {table} WHERE {column} = ?", TID)
    _add_title(new, TID, "tv", "One Piece", "2026-12-21 10:00:00")
    _add_watch(new, TID, "2026-12-21 20:00:00", season=1, episode=1)
    push_title(_backend(drv), new, KEY) if by == "push" else _sync(drv, new)
    doc = _docs(drv, NAME)[0]
    assert doc["hidden_at"] == "2026-12-20 20:00:00"
    assert doc["season_layout"]["choice"] == "tmdb"
    assert len(doc["watch"]) == 1
    _sync(drv, a)
    assert _state(new) == _state(a)
    _assert_settled(drv, a, new)
