"""Saves made after another PC's clock ran ahead (v0.5.1).

Sync keeps the newest row, so a row stamped 2031 beat every later change
until 2031. A save now gets a time at least a second after the row it
changes.
"""
import sqlite3
import time

import httpx
import pytest

from app import watch
from app.db import init_db
from app.drive_auth import _store_tokens, get_valid_access_token
from app.seasons import store_choice, stored_choice
from app.sync import _merge_doc, build_local_doc
from tests.test_drive_auth import FAKE_CLIENT_ID, FAKE_CLIENT_SECRET, _set
from tests.test_sync_changed_only import _sync, _two_pcs

AHEAD = "2031-01-01 00:00:00"


def _run(db, sql, *args):
    conn = sqlite3.connect(str(db))
    try:
        rows = conn.execute(sql, args).fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


def _row(db):
    return _run(db, "SELECT completed, position_ms, updated_at FROM watch_progress "
                    "WHERE title_id = 79744 AND episode = 3")[0]


@pytest.mark.parametrize("stamp, after", [
    (AHEAD, "2031-01-01 00:00:01"),
    ("2031-01-01T00:00:00Z", "2031-01-01 00:00:01"),
    ("2031-01-01T00:00:00.123Z", "2031-01-01 00:00:01"),
])
@pytest.mark.parametrize("save", ["play", "watched", "unwatched"])
def test_a_save_is_newer_than_a_row_from_the_future(tmp_path, save, stamp, after):
    drv, a, b = _two_pcs(tmp_path)
    done = 0 if save == "watched" else 1
    _run(a, "UPDATE watch_progress SET completed = ?, updated_at = ? "
            "WHERE title_id = 79744", done, stamp)
    _sync(drv, a)
    _sync(drv, b)
    assert _row(b)[2] == stamp
    # B's clock is right.
    if save == "play":
        watch.upsert_progress(b, 79744, 1_234_000, 2_580_000, season=7, episode=3,
                              media_type="tv")
    elif save == "watched":
        watch.upsert_complete(b, 79744, 7, 3, "tv")
    else:
        watch.upsert_uncomplete(b, 79744, 7, 3, "tv")
    saved = _row(b)
    assert saved[2] == after
    _sync(drv, b)
    _sync(drv, a)
    _sync(drv, b)
    assert _row(a) == _row(b) == saved


@pytest.mark.parametrize("stamp", [None, "", "2020-01-01 00:00:00"])
def test_a_normal_save_is_stamped_now(tmp_path, stamp):
    drv, a, b = _two_pcs(tmp_path)
    _run(a, "UPDATE watch_progress SET updated_at = ? WHERE title_id = 79744", stamp)
    now = _run(a, "SELECT datetime('now')")[0][0]
    watch.upsert_complete(a, 79744, 7, 3, "tv")
    assert now <= _row(a)[2] <= _run(a, "SELECT datetime('now')")[0][0]


def test_two_saves_in_the_same_second_differ(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    times = []
    for ms in (1000, 2000, 3000):
        watch.upsert_progress(a, 79744, ms, 2_580_000, season=7, episode=3, media_type="tv")
        times.append(_row(a)[2])
    assert times == sorted(set(times))


def test_a_season_layout_chosen_after_one_from_the_future_wins(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _run(a, "INSERT INTO season_layout VALUES (209867, 'tv', 'tmdb', ?)", AHEAD)
    store_choice(str(a), 209867, "auto")
    _run(b, "INSERT INTO season_layout VALUES (209867, 'tv', 'tmdb', ?)", AHEAD)
    conn = sqlite3.connect(str(b))
    conn.row_factory = sqlite3.Row
    _merge_doc(conn, build_local_doc(a, "tv:209867"))
    conn.commit()
    conn.close()
    assert stored_choice(str(b), 209867) == "auto"


def test_hiding_again_after_a_hide_from_the_future_is_newer(tmp_path):
    from tests.test_sync_hide import _client
    drv, a, b = _two_pcs(tmp_path)
    _run(a, "INSERT INTO continue_hidden VALUES (209867, 'tv', ?)", AHEAD)
    _client(str(a)).post("/watch/hide", json={"title_id": 209867, "type": "tv"})
    assert _run(a, "SELECT hidden_at FROM continue_hidden") == [("2031-01-01 00:00:01",)]


# --- the Drive sign-in --------------------------------------------------------

def _token_client(calls):
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"access_token": "at_new", "expires_in": 3599})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_a_token_stored_while_the_clock_ran_ahead_is_refreshed(tmp_path, monkeypatch):
    db = str(tmp_path / "d.db")
    init_db(db)
    _set(db, "drive_client_id", FAKE_CLIENT_ID)
    _set(db, "drive_client_secret", FAKE_CLIENT_SECRET)
    now = time.time()
    with monkeypatch.context() as mp:
        mp.setattr("app.drive_auth.time.time", lambda: now + 86400)
        _store_tokens(db, {"access_token": "at_old", "refresh_token": "rt",
                           "expires_in": 3599})
    calls = []
    client = _token_client(calls)
    assert get_valid_access_token(db, client) == "at_new"
    # Stored with the right clock: used as it is.
    assert get_valid_access_token(db, client) == "at_new"
    assert len(calls) == 1


def test_a_token_that_says_it_lives_longer_isnt_refreshed_each_time(tmp_path):
    db = str(tmp_path / "d.db")
    init_db(db)
    _store_tokens(db, {"access_token": "at", "refresh_token": "rt", "expires_in": 86400})
    calls = []
    assert get_valid_access_token(db, _token_client(calls)) == "at"
    assert calls == []
