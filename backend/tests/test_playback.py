"""Tests for app.playback.PlaybackWatcher (v0.3.0 item 6, and item 3's end
of file), with a scripted fake mpv client and a real temporary DB.

Most tests drive the watcher one tick at a time (poll_s is huge, so its
thread never ticks by itself); one test runs the real thread end to end.
"""

import sqlite3
import time

import pytest

from app import watch
from app.db import init_db
from app.mpv import MpvError
from app.playback import PlaybackSession, PlaybackWatcher

EP = PlaybackSession(title_id=79744, type="tv", season=8, episode=10)
MOVIE = PlaybackSession(title_id=872585, type="movie")


class ScriptedMpv:
    """read_state() returns the next scripted state; is_alive() is a flag."""

    def __init__(self, states=()):
        self.states = list(states)
        self.alive = True
        self.reads = 0

    def push(self, **st):
        self.states.append(st)

    def is_alive(self):
        return self.alive

    def read_state(self):
        self.reads += 1
        if not self.states:
            raise MpvError("no state scripted")
        st = dict(self.states.pop(0))
        st.setdefault("events", [])
        st.setdefault("idle", False)
        st.setdefault("pause", False)
        return st


class FakePusher:
    def __init__(self):
        self.keys = []

    def schedule(self, key):
        self.keys.append(key)


def _add_titles(db):
    import sqlite3
    conn = sqlite3.connect(str(db))
    conn.executemany(
        "INSERT INTO titles (tmdb_id, type, title, updated_at) "
        "VALUES (?, ?, ?, datetime('now'))",
        [(EP.title_id, "tv", "The Rookie"), (MOVIE.title_id, "movie", "Oppenheimer")])
    conn.commit()
    conn.close()


def _setup(tmp_path, states=()):
    db = tmp_path / "t.db"
    init_db(db)
    _add_titles(db)
    mpv = ScriptedMpv(states)
    pusher = FakePusher()
    w = PlaybackWatcher(mpv, str(db), get_pusher=lambda: pusher, poll_s=3600)
    return w, mpv, pusher, str(db)


def _tick(w, session):
    with w._lock:
        w._tick(session)


def _progress(db, s):
    return watch.get_progress(db, s.title_id, s.season, s.episode, s.type)


def test_saves_every_ten_seconds_of_movement(tmp_path):
    w, mpv, _, db = _setup(tmp_path)
    w.start(EP)
    for t in (100.0, 104.0, 108.0, 111.0):
        mpv.push(time_pos=t, duration=2700.0)
        _tick(w, EP)
    row = _progress(db, EP)
    # Saved at 100 (first sight) and 111 (11 s later), not at 104 or 108.
    assert row["position_ms"] == 111000
    assert row["completed"] == 0


def test_saves_when_paused(tmp_path):
    w, mpv, _, db = _setup(tmp_path)
    w.start(EP)
    mpv.push(time_pos=100.0, duration=2700.0)
    _tick(w, EP)
    mpv.push(time_pos=103.0, duration=2700.0, pause=True)
    _tick(w, EP)
    assert _progress(db, EP)["position_ms"] == 103000


def test_end_of_file_saves_as_watched_and_reports_ended(tmp_path):
    w, mpv, pusher, db = _setup(tmp_path)
    w.start(EP)
    mpv.push(time_pos=2690.0, duration=2700.0)
    _tick(w, EP)
    # mpv's window closes at the end but the process stays (--idle).
    mpv.push(time_pos=None, duration=None, idle=True,
             events=[{"event": "end-file", "reason": "eof"}])
    _tick(w, EP)
    row = _progress(db, EP)
    assert row["completed"] == 1
    assert row["position_ms"] == 2690000
    st = w.state()
    assert st["ended"] is True and st["playing"] is False and st["error"] is None
    assert not w.active
    assert pusher.keys[-1] == "tv:79744"  # the cloud push was scheduled


def test_idle_after_playing_counts_as_ended_without_an_event(tmp_path):
    w, mpv, _, _ = _setup(tmp_path)
    w.start(MOVIE)
    mpv.push(time_pos=50.0, duration=6000.0)
    _tick(w, MOVIE)
    mpv.push(time_pos=None, duration=None, idle=True)
    _tick(w, MOVIE)
    assert w.state()["ended"] is True


def test_process_exit_saves_last_position(tmp_path):
    """mpv closed with q (or its window's X): its process exits."""
    w, mpv, _, db = _setup(tmp_path)
    w.start(MOVIE)
    mpv.push(time_pos=1234.0, duration=6000.0)
    _tick(w, MOVIE)
    mpv.alive = False
    _tick(w, MOVIE)
    assert _progress(db, MOVIE)["position_ms"] == 1234000
    st = w.state()
    assert st["playing"] is False and st["ended"] is False
    assert not w.active


def test_unknown_duration_never_marks_watched(tmp_path):
    w, mpv, _, db = _setup(tmp_path)
    w.start(MOVIE)
    mpv.push(time_pos=5000.0, duration=None)
    _tick(w, MOVIE)
    w.end(save=True)
    row = _progress(db, MOVIE)
    assert row["position_ms"] == 5000000 and row["completed"] == 0


def test_failed_load_reports_an_error_and_saves_nothing(tmp_path):
    w, mpv, _, db = _setup(tmp_path)
    w.start(MOVIE)
    mpv.push(time_pos=None, duration=None, idle=True,
             events=[{"event": "end-file", "reason": "error"}])
    _tick(w, MOVIE)
    st = w.state()
    assert st["ended"] is True and st["error"] == "Couldn't play this file"
    assert _progress(db, MOVIE) is None


def test_slow_start_is_not_mistaken_for_a_failure(tmp_path):
    w, mpv, _, _ = _setup(tmp_path)
    w.start(MOVIE)
    # Still loading (idle, no time_pos, no error) well inside the grace time.
    mpv.push(time_pos=None, duration=None, idle=True)
    _tick(w, MOVIE)
    assert w.active and w.state()["ended"] is False


def test_new_session_saves_the_old_one_first(tmp_path):
    w, mpv, _, db = _setup(tmp_path)
    w.start(EP)
    mpv.push(time_pos=600.0, duration=2700.0)
    _tick(w, EP)
    mpv.push(time_pos=605.0, duration=2700.0)  # read by the final save
    w.start(MOVIE)
    assert _progress(db, EP)["position_ms"] == 605000
    assert w.active


def test_end_without_playing_keeps_an_existing_resume_point(tmp_path):
    w, mpv, _, db = _setup(tmp_path)
    watch.upsert_progress(db, MOVIE.title_id, 600000, 6000000,
                          media_type="movie")
    w.start(MOVIE)
    mpv.alive = False
    w.end(save=True)
    assert _progress(db, MOVIE)["position_ms"] == 600000


def test_state_never_reads_mpv(tmp_path):
    w, mpv, _, _ = _setup(tmp_path)
    w.start(MOVIE)
    before = mpv.reads
    for _ in range(5):
        w.state()
    assert mpv.reads == before


def test_thread_saves_while_nobody_is_on_now_playing(tmp_path):
    """The real thread, end to end: saves and notices the end on its own."""
    db = tmp_path / "t.db"
    init_db(db)
    mpv = ScriptedMpv()
    for t in range(0, 40, 4):
        mpv.push(time_pos=2660.0 + t, duration=2700.0)
    mpv.push(time_pos=None, duration=None, idle=True,
             events=[{"event": "end-file", "reason": "eof"}])
    w = PlaybackWatcher(mpv, str(db), poll_s=0.01)
    w.start(EP)
    deadline = time.monotonic() + 5
    while w.active and time.monotonic() < deadline:
        time.sleep(0.02)
    assert w.state()["ended"] is True
    row = watch.get_progress(str(db), EP.title_id, EP.season, EP.episode, "tv")
    assert row["completed"] == 1


def test_subtitles_are_chosen_once_after_the_first_frame(tmp_path):
    """v0.4.0: full subtitles over "Signs & Songs" (MpvClient.choose_full_
    subtitles), asked once per session, only after the file plays."""
    w, mpv, _, db = _setup(tmp_path)
    asked = []
    mpv.choose_full_subtitles = lambda slang: asked.append(list(slang)) or "signs -> full"
    w.start(EP, slang=["en"])
    mpv.push(time_pos=None, duration=None)  # still loading
    _tick(w, EP)
    assert asked == []
    for t in (1.0, 2.0, 3.0):
        mpv.push(time_pos=t, duration=1400.0)
        _tick(w, EP)
    assert asked == [["en"]]
    w.end(save=False)


def test_a_rewatch_is_in_progress_again_once_it_gets_going(tmp_path):
    """The user, 2026-12-09: rewatching something watched kept it "watched",
    so stopping halfway lost the place and cards showed it finished. After
    REWATCH_RESET_MS of playing it's in progress again; at the end it's
    watched again."""
    w, mpv, pusher, db = _setup(tmp_path)
    watch.upsert_progress(db, MOVIE.title_id, 7000_000, 7200_000, completed=True,
                          media_type="movie")
    w.start(MOVIE)
    mpv.push(time_pos=30.0, duration=7200.0)  # a peek: still watched
    _tick(w, MOVIE)
    assert _progress(db, MOVIE)["completed"] == 1
    mpv.push(time_pos=130.0, duration=7200.0)  # really rewatching
    _tick(w, MOVIE)
    row = _progress(db, MOVIE)
    assert (row["completed"], row["position_ms"]) == (0, 130000)
    mpv.push(time_pos=6600.0, duration=7200.0)  # reaches the end again
    _tick(w, MOVIE)
    assert _progress(db, MOVIE)["completed"] == 1
    w.end(save=False)


def test_a_first_watch_never_restarts_and_completed_stays_monotonic(tmp_path):
    w, mpv, _, db = _setup(tmp_path)
    w.start(MOVIE)
    mpv.push(time_pos=6600.0, duration=7200.0)
    _tick(w, MOVIE)
    mpv.push(time_pos=300.0, duration=7200.0)  # seek back in the same session
    _tick(w, MOVIE)
    assert _progress(db, MOVIE)["completed"] == 1
    w.end(save=False)


# -- saving that fails ---------------------------------------------------------

def _broken_saves(monkeypatch):
    """watch.upsert_progress fails while on["broken"]."""
    on, real = {"broken": True}, watch.upsert_progress

    def save(*a, **kw):
        if on["broken"]:
            raise sqlite3.OperationalError("disk I/O error")
        return real(*a, **kw)

    monkeypatch.setattr(watch, "upsert_progress", save)
    return on


def _notices(mpv):
    mpv.sent = []
    mpv.command = lambda cmd: mpv.sent.append(cmd) or {"error": "success"}
    return mpv.sent


@pytest.mark.parametrize("free,says", [(0, "the disk is full"), (10 ** 10, "right now")])
def test_two_failed_saves_in_a_row_say_so_once_over_the_video(tmp_path, monkeypatch, free, says):
    monkeypatch.setattr("app.playback.shutil.disk_usage",
                        lambda p: type("Usage", (), {"free": free})())
    w, mpv, _, _ = _setup(tmp_path)
    sent = _notices(mpv)
    _broken_saves(monkeypatch)
    w.start(EP)
    for i, t in enumerate((100.0, 102.0, 104.0, 130.0)):
        mpv.push(time_pos=t, duration=2700.0)
        _tick(w, EP)
        assert len(sent) == (0 if i == 0 else 1), "after the second, and only then"
    assert sent[0][0] == "show-text" and says in sent[0][1]
    # The next episode is another playback.
    w.start(MOVIE)
    for t in (10.0, 12.0):
        mpv.push(time_pos=t, duration=6000.0)
        _tick(w, MOVIE)
    assert len(sent) == 2


def test_one_failed_save_now_and_then_says_nothing(tmp_path, monkeypatch):
    w, mpv, _, db = _setup(tmp_path)
    sent = _notices(mpv)
    on = _broken_saves(monkeypatch)
    w.start(EP)
    for t, broken in ((100.0, True), (102.0, False), (120.0, True), (122.0, False)):
        on["broken"] = broken
        mpv.push(time_pos=t, duration=2700.0)
        _tick(w, EP)
    assert sent == [] and _progress(db, EP)["position_ms"] == 122000


def test_a_notice_mpv_didnt_take_is_tried_again(tmp_path, monkeypatch):
    w, mpv, _, _ = _setup(tmp_path)
    _broken_saves(monkeypatch)
    asked = []

    def command(cmd):
        asked.append(cmd)
        if len(asked) == 1:
            raise MpvError("busy")

    mpv.command = command
    w.start(EP)
    for t in (100.0, 102.0, 104.0, 106.0):
        mpv.push(time_pos=t, duration=2700.0)
        _tick(w, EP)
    assert len(asked) == 2 and w.active
