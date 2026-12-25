"""HDR switching before the film starts (v0.3.0 review §8).

When the switcher could act, /play loads the file paused, waits for the
first frame's video params, lets the switcher decide, gives the display
time to change mode after a switch, and only then unpauses, so the black
of the mode change comes before the film, not 2 s into it. It must never
leave a file paused, and never stop playback over HDR.
"""

import pytest
from fastapi.testclient import TestClient

from app.db import init_db
from app.main import app
from app.mpv import MpvError
from app.routers import play as play_router

DISPLAY = "\\\\.\\DISPLAY1"


class FakeMpv:
    def __init__(self, gamma="pq", params_after=0, fail_play=False, loaded=True):
        self.calls = []
        self.gamma, self.params_after = gamma, params_after
        self.fail_play, self.loaded = fail_play, loaded
        self.params_reads = 0

    def ensure_running(self, screen=None, mode=None):
        pass

    def set_track_prefs(self, alang, slang):
        return []

    def pause(self):
        self.calls.append("pause")

    def resume(self):
        self.calls.append("resume")

    def play(self, target):
        self.calls.append("play")
        if self.fail_play:
            raise MpvError("loadfile failed")

    def wait_loaded(self, timeout=15.0):
        self.calls.append("wait_loaded")
        return self.loaded

    def set_position(self, s):
        self.calls.append(("seek", s))

    def get_property(self, name):
        if name == "video-params":
            self.params_reads += 1
            if self.params_reads <= self.params_after or self.gamma is None:
                raise MpvError("property unavailable")
            return {"pixelformat": "p010", "gamma": self.gamma}
        if name == "display-names":
            return [DISPLAY]
        raise MpvError(name)

    def read_position(self):
        return {"time_pos": 0.0, "duration": 60.0, "pause": False}

    def is_alive(self):
        return True

    def stop(self):
        pass


class FakeSwitcher:
    def __init__(self, can=True, switches=True, mpv=None):
        self.can, self.switches, self.mpv = can, switches, mpv
        self.loaded, self.restores = [], 0

    def can_switch(self):
        return self.can

    def video_loaded(self, transfer, display):
        self.loaded.append((transfer, display))
        if self.mpv is not None:
            self.mpv.calls.append("hdr")
        return self.switches and transfer in ("pq", "hlg")

    def restore(self):
        self.restores += 1


class FakeWatcher:
    def __init__(self):
        self.started = []

    def end(self, save=True):
        pass

    def start(self, session, hdr_checked=False, slang=None, display=None,
              low_spec=False, low_spec_applied=False):
        self.started.append((session, hdr_checked))
        self.low_spec = (low_spec, low_spec_applied)

    def state(self):
        return {"playing": True}


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    init_db(db)
    monkeypatch.setattr(play_router, "_fetched_original_language", lambda *a: None)
    monkeypatch.setattr(play_router, "_HDR_SETTLE_S", 0.05)
    monkeypatch.setattr(play_router, "_HDR_PARAMS_WAIT_S", 0.3)
    with TestClient(app, raise_server_exceptions=False) as client:
        saved = (app.state.mpv, app.state.watcher, app.state.hdr, app.state.db_path)
        app.state.db_path = db
        app.state.watcher = FakeWatcher()
        try:
            yield client
        finally:
            app.state.mpv, app.state.watcher, app.state.hdr, app.state.db_path = saved


def _setup(mpv, sw):
    app.state.mpv = mpv
    app.state.hdr = sw
    if sw is not None:
        sw.mpv = mpv


def _play(client, **extra):
    body = {"url": "http://x/v.mkv", "title_id": 5, "type": "movie", **extra}
    return client.post("/play", json=body)


def test_hdr_file_switches_while_paused_then_plays(env):
    mpv, sw = FakeMpv("pq"), FakeSwitcher()
    _setup(mpv, sw)
    assert _play(env).status_code == 200
    assert mpv.calls == ["pause", "play", "wait_loaded", "hdr", "resume"]
    assert sw.loaded == [("pq", DISPLAY)]
    session, checked = app.state.watcher.started[0]
    assert checked is True  # the watcher won't check again


def test_resume_position_is_set_before_unpausing(env):
    mpv, sw = FakeMpv("pq"), FakeSwitcher()
    _setup(mpv, sw)
    _play(env, start_seconds=120)
    assert mpv.calls == ["pause", "play", "wait_loaded", ("seek", 120.0), "hdr", "resume"]


def test_sdr_file_is_decided_without_switching(env):
    mpv, sw = FakeMpv("bt.1886"), FakeSwitcher()
    _setup(mpv, sw)
    _play(env)
    assert sw.loaded == [("bt.1886", DISPLAY)]
    assert mpv.calls[-1] == "resume"
    assert app.state.watcher.started[0][1] is True


def test_waits_for_video_params(env):
    mpv, sw = FakeMpv("pq", params_after=2), FakeSwitcher()
    _setup(mpv, sw)
    _play(env)
    assert sw.loaded == [("pq", DISPLAY)] and mpv.params_reads == 3


def test_no_video_params_in_time_leaves_it_to_the_watcher(env):
    mpv, sw = FakeMpv(gamma=None), FakeSwitcher()
    _setup(mpv, sw)
    _play(env)
    assert sw.loaded == []
    assert mpv.calls[-1] == "resume"
    assert app.state.watcher.started[0][1] is False


def test_file_that_never_loads_is_not_checked_but_still_unpaused(env):
    mpv, sw = FakeMpv("pq", loaded=False), FakeSwitcher()
    _setup(mpv, sw)
    _play(env)
    assert sw.loaded == [] and mpv.calls[-1] == "resume"
    assert app.state.watcher.started[0][1] is False


def test_switching_off_or_unavailable_plays_as_before(env):
    mpv, sw = FakeMpv("pq"), FakeSwitcher(can=False)
    _setup(mpv, sw)
    _play(env)
    assert mpv.calls == ["play", "resume"]  # no pause, no wait
    assert app.state.watcher.started[0][1] is False


def test_untracked_play_doesnt_switch(env):
    mpv, sw = FakeMpv("pq"), FakeSwitcher()
    _setup(mpv, sw)
    env.post("/play", json={"url": "http://x/v.mkv"})  # no title: no watcher session
    assert "pause" not in mpv.calls and sw.loaded == []


def test_a_failed_load_switches_back_and_unpauses(env):
    mpv, sw = FakeMpv("pq", fail_play=True), FakeSwitcher()
    _setup(mpv, sw)
    r = _play(env)
    assert r.status_code >= 500
    assert sw.restores == 1 and mpv.calls[-1] == "resume"
    assert app.state.watcher.started == []


def test_settle_time_only_after_a_switch(env, monkeypatch):
    monkeypatch.setattr(play_router, "_HDR_SETTLE_S", 1.75)
    for gamma, waits in (("bt.1886", []), ("pq", [("wait", 1.75)])):
        mpv = FakeMpv(gamma)
        sw = FakeSwitcher(mpv=mpv)
        _setup(mpv, sw)
        with monkeypatch.context() as m:
            m.setattr(play_router.time, "sleep", lambda s: mpv.calls.append(("wait", s)))
            _play(env)
        # Between the switch and the first frame: the display gets its time.
        after = mpv.calls[mpv.calls.index("hdr") + 1:]
        assert after == [*waits, "resume"]


# --- The watcher honours hdr_checked ----------------------------------------

def test_watcher_skips_its_check_when_play_already_decided(tmp_path):
    from app.playback import PlaybackSession, PlaybackWatcher

    class Mpv:
        def is_alive(self):
            return True

        def read_state(self):
            return {"time_pos": 5.0, "duration": 100.0, "pause": False,
                    "idle": False, "events": []}

        def get_property(self, name):
            raise AssertionError("the watcher must not read video params again")

    class Sw:
        restores = 0

        def video_loaded(self, *a):
            raise AssertionError("already decided by /play")

        def restore(self):
            Sw.restores += 1

    db = str(tmp_path / "w.db")
    init_db(db)
    w = PlaybackWatcher(Mpv(), db, poll_s=3600, hdr=Sw())
    s = PlaybackSession(title_id=1, type="movie")
    w.start(s, hdr_checked=True)
    with w._lock:
        w._tick(s)
    w.end()
    assert Sw.restores == 1  # still switches back at the end


def test_hdr_switches_the_monitor_mpv_plays_on_not_the_one_it_names(env, monkeypatch):
    """The user, 2026-12-09: playing on the second monitor, mpv (loaded,
    paused) still said \\\\.\\DISPLAY1 and the first monitor switched. The
    app's own monitor (display.app_monitor), which mpv is opened on, wins."""
    monkeypatch.setattr(play_router, "app_monitor", lambda: (1, "\\\\.\\DISPLAY2"))
    mpv, sw = FakeMpv("pq"), FakeSwitcher()
    _setup(mpv, sw)
    assert _play(env).status_code == 200
    assert sw.loaded == [("pq", "\\\\.\\DISPLAY2")]
