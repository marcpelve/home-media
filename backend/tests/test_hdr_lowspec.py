"""Low spec HDR for an HDR video on an SDR screen (v0.4.3, app/hdr_lowspec.py).

From the user's runtime tests on the HTPC (round 1 testing, 2026-12-19):
vo=gpu + the fast profile made HDR titles smooth on its 4K30 TV, where
gpu-next's tone mapping took longer than a frame lasts. This checks:
- when it applies: HDR video, the screen staying SDR, the setting on, not
  Dolby Vision without an HDR10 base (profile 5 / 10);
- /play applies it while the file is still paused, also with HDR switching
  off, and leaves playback exactly as before with the setting off;
- mpv is restarted before the next file, so nothing carries over;
- the late-frame watch falls back to video-sync=audio once, and only when
  frames keep coming late;
- HdrSwitcher.output_hdr, and the setting's validation.
"""

import pytest
from fastapi.testclient import TestClient

from app import hdr_lowspec
from app.db import init_db
from app.hdr import HdrState, HdrSwitcher
from app.main import app
from app.mpv import MpvClient, MpvError
from app import playback
from app.playback import PlaybackSession, PlaybackWatcher
from app.routers import play as play_router
from app.routers.settings import update, view

from tests.test_hdr import DISPLAY, FakeApi, _db, _set
from tests.test_mpv import InMemoryTransport, make_responder
from tests.test_play_hdr_first import FakeMpv, FakeSwitcher, FakeWatcher


class LowSpecMpv(FakeMpv):
    """FakeMpv plus what low spec uses: set_property, command, the Dolby
    Vision profile and the restart mark."""

    def __init__(self, gamma="pq", dv_profile=None, refuse_vo=False, **kw):
        super().__init__(gamma, **kw)
        self.dv_profile, self.refuse_vo = dv_profile, refuse_vo
        self.props, self.commands, self.fresh = {}, [], None

    def get_property(self, name):
        if name == "current-tracks/video/dolby-vision-profile":
            if self.dv_profile is None:
                raise MpvError("property unavailable")
            return self.dv_profile
        if name in self.props:
            return self.props[name]
        return super().get_property(name)

    def set_property(self, name, value):
        if name == "vo" and self.refuse_vo:
            raise MpvError("error running command")
        self.calls.append(("set", name, value))
        self.props[name] = value

    def command(self, cmd, timeout=10.0):
        self.calls.append(tuple(cmd))
        return {"error": "success"}

    def mark_needs_fresh_start(self, reason):
        self.fresh = reason


class LowSpecSwitcher(FakeSwitcher):
    def __init__(self, out_hdr=False, **kw):
        super().__init__(**kw)
        self.out_hdr = out_hdr

    def output_hdr(self, display):
        return self.out_hdr

    def video_loaded(self, transfer, display):
        # Like HdrSwitcher: with switching off it never switches.
        switched = super().video_loaded(transfer, display)
        return switched and self.can


LOW_SPEC_CALLS = [("set", "vo", "gpu"), ("apply-profile", "fast")]


# --- maybe_apply: when it applies -------------------------------------------

def test_hdr_on_an_sdr_screen_gets_vo_gpu_and_the_fast_profile():
    mpv = LowSpecMpv(dv_profile=8)
    assert hdr_lowspec.maybe_apply(mpv, LowSpecSwitcher(), "pq", DISPLAY, switched=False)
    assert mpv.calls == LOW_SPEC_CALLS
    assert mpv.fresh  # restarted before the next file


@pytest.mark.parametrize("transfer", ["bt.1886", "srgb", None, ""])
def test_sdr_video_is_left_alone(transfer):
    mpv = LowSpecMpv(transfer)
    assert not hdr_lowspec.maybe_apply(mpv, LowSpecSwitcher(), transfer, DISPLAY, False)
    assert mpv.calls == [] and mpv.fresh is None


def test_hlg_counts_as_hdr():
    mpv = LowSpecMpv("hlg")
    assert hdr_lowspec.maybe_apply(mpv, LowSpecSwitcher(), "hlg", DISPLAY, False)


def test_not_when_the_display_was_switched_to_hdr():
    mpv = LowSpecMpv()
    assert not hdr_lowspec.maybe_apply(mpv, LowSpecSwitcher(), "pq", DISPLAY, switched=True)
    assert mpv.calls == []


def test_not_when_windows_hdr_is_already_on():
    mpv = LowSpecMpv()
    assert not hdr_lowspec.maybe_apply(mpv, LowSpecSwitcher(out_hdr=True), "pq", DISPLAY, False)
    assert mpv.calls == []


def test_unknown_output_state_counts_as_sdr():
    mpv = LowSpecMpv()
    assert hdr_lowspec.maybe_apply(mpv, LowSpecSwitcher(out_hdr=None), "pq", DISPLAY, False)


@pytest.mark.parametrize("profile", [5, 10])
def test_dolby_vision_without_an_hdr10_base_keeps_the_default_renderer(profile):
    """vo=gpu doesn't do Dolby Vision reshaping: profile 5 shows green/purple."""
    mpv = LowSpecMpv(dv_profile=profile)
    assert not hdr_lowspec.maybe_apply(mpv, LowSpecSwitcher(), "pq", DISPLAY, False)
    assert mpv.calls == []


@pytest.mark.parametrize("profile", [7, 8, None])
def test_dolby_vision_with_a_base_layer_or_none_applies(profile):
    """The user's test file: Hybrid DV + HDR10+ (profile 8), right colours."""
    mpv = LowSpecMpv(dv_profile=profile)
    assert hdr_lowspec.maybe_apply(mpv, LowSpecSwitcher(), "pq", DISPLAY, False)


def test_a_refused_vo_change_keeps_the_defaults_and_no_restart():
    mpv = LowSpecMpv(refuse_vo=True)
    assert not hdr_lowspec.maybe_apply(mpv, LowSpecSwitcher(), "pq", DISPLAY, False)
    assert mpv.fresh is None and mpv.calls == []


def test_a_failed_fast_profile_still_counts_and_restarts_mpv_next_time():
    class NoProfile(LowSpecMpv):
        def command(self, cmd, timeout=10.0):
            raise MpvError("no such profile")

    mpv = NoProfile()
    assert hdr_lowspec.maybe_apply(mpv, LowSpecSwitcher(), "pq", DISPLAY, False)
    assert mpv.fresh


# --- /play ----------------------------------------------------------------

@pytest.fixture
def env(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    init_db(db)
    monkeypatch.setattr(play_router, "_fetched_original_language", lambda *a: None)
    monkeypatch.setattr(play_router, "_HDR_SETTLE_S", 0.05)
    monkeypatch.setattr(play_router, "_HDR_PARAMS_WAIT_S", 0.3)
    monkeypatch.setattr(play_router, "app_monitor", lambda: (0, DISPLAY))
    with TestClient(app, raise_server_exceptions=False) as client:
        saved = (app.state.mpv, app.state.watcher, app.state.hdr, app.state.db_path)
        app.state.db_path = db
        app.state.watcher = FakeWatcher()
        try:
            yield client, db
        finally:
            app.state.mpv, app.state.watcher, app.state.hdr, app.state.db_path = saved


def _play(client):
    return client.post("/play", json={"url": "http://x/v.mkv", "title_id": 5, "type": "movie"})


def test_play_applies_low_spec_while_paused_with_switching_off(env):
    """The HTPC: HDR switching off, low spec on. The file loads paused, the
    renderer changes, then it plays."""
    client, db = env
    _set(db, hdr_lowspec.SETTING, hdr_lowspec.LOW_SPEC)
    mpv, sw = LowSpecMpv("pq", dv_profile=8), LowSpecSwitcher(can=False)
    app.state.mpv, app.state.hdr, sw.mpv = mpv, sw, mpv
    assert _play(client).status_code == 200
    assert mpv.calls == ["pause", "play", "wait_loaded", "hdr", *LOW_SPEC_CALLS, "resume"]
    assert app.state.watcher.low_spec == (True, True)
    assert app.state.watcher.started[0][1] is True


def test_play_with_best_quality_and_switching_off_is_unchanged(env):
    client, db = env
    mpv, sw = LowSpecMpv("pq"), LowSpecSwitcher(can=False)
    app.state.mpv, app.state.hdr, sw.mpv = mpv, sw, mpv
    _play(client)
    assert mpv.calls == ["play", "resume"]  # no pause, no check: as before 0.4.3
    assert app.state.watcher.low_spec == (False, False)


def test_play_sdr_file_with_low_spec_on_plays_normally(env):
    client, db = env
    _set(db, hdr_lowspec.SETTING, hdr_lowspec.LOW_SPEC)
    mpv, sw = LowSpecMpv("bt.1886"), LowSpecSwitcher(can=False)
    app.state.mpv, app.state.hdr, sw.mpv = mpv, sw, mpv
    _play(client)
    assert mpv.calls == ["pause", "play", "wait_loaded", "hdr", "resume"]
    assert app.state.watcher.low_spec == (True, False)


def test_play_switches_to_hdr_when_it_can_and_skips_low_spec(env):
    client, db = env
    _set(db, hdr_lowspec.SETTING, hdr_lowspec.LOW_SPEC)
    mpv, sw = LowSpecMpv("pq"), LowSpecSwitcher(can=True)
    app.state.mpv, app.state.hdr, sw.mpv = mpv, sw, mpv
    _play(client)
    assert ("set", "vo", "gpu") not in mpv.calls
    assert app.state.watcher.low_spec == (True, False)


def test_play_without_params_in_time_leaves_low_spec_to_the_watcher(env):
    client, db = env
    _set(db, hdr_lowspec.SETTING, hdr_lowspec.LOW_SPEC)
    mpv, sw = LowSpecMpv(gamma=None), LowSpecSwitcher(can=False)
    app.state.mpv, app.state.hdr, sw.mpv = mpv, sw, mpv
    _play(client)
    assert mpv.calls[-1] == "resume"
    assert app.state.watcher.started[0][1] is False
    assert app.state.watcher.low_spec == (True, False)


# --- mpv is restarted before the next file ---------------------------------

def test_mpv_restarts_after_a_low_spec_file_only():
    spawns = []
    client = MpvClient(transport=InMemoryTransport(make_responder({})))
    client._spawn_process = lambda: spawns.append(client.launch_args())
    try:
        client.ensure_running(screen=0, mode="exclusive")
        client.ensure_running(screen=0, mode="exclusive")
        assert len(spawns) == 1                       # normal file: reused
        client.mark_needs_fresh_start("hdr low spec")
        assert client.needs_fresh_start
        client.ensure_running(screen=0, mode="exclusive")
        assert len(spawns) == 2                       # fresh launch options
        assert not client.needs_fresh_start
        assert "--vo=gpu" not in spawns[1]
        client.ensure_running(screen=0, mode="exclusive")
        assert len(spawns) == 2                       # and reused again
    finally:
        client.stop()


def test_set_property_raises_on_an_mpv_error():
    def responder(raw):
        import json
        reply = {"request_id": json.loads(raw)["request_id"], "error": "property unavailable"}
        return json.dumps(reply).encode() + b"\n"

    client = MpvClient(transport=InMemoryTransport(responder))
    client.start(spawn=False)
    try:
        with pytest.raises(MpvError):
            client.set_property("vo", "gpu")
    finally:
        client.stop()


# --- the late-frame watch ---------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Feed:
    """Drives a FallbackWatch like the watcher: one poll every 2 s, the
    position moving with the clock unless paused or seeked."""

    def __init__(self):
        self.clock = Clock()
        self.fb = hdr_lowspec.FallbackWatch(now=self.clock)
        self.late = 0
        self.pos = 100.0

    def poll(self, new_late=0, paused=False, seek_to=None):
        self.clock.t += 2
        if seek_to is not None:
            self.pos = seek_to
        elif not paused:
            self.pos += 2
        self.late += new_late
        return self.fb.update(self.late, paused=paused, time_pos=self.pos)

    def past_grace(self):
        while self.clock.t < self.fb.GRACE_S:
            assert not self.poll()


def test_fallback_ignores_the_start_and_the_renderer_switch():
    f = Feed()
    assert not any(f.poll(30) for _ in range(7))  # 14 s of start-up drops


def test_fallback_when_frames_keep_coming_late():
    """A GPU that can't keep up: late frames on every poll."""
    f = Feed()
    f.past_grace()
    fired = [f.poll(3) for _ in range(6)]
    assert fired == [False, False, False, False, True, False]
    assert f.fb.done and "15 late frames" in f.fb.summary()
    assert not f.poll(50)  # once only


def test_one_burst_is_not_enough():
    """A single hitch, however big, is one poll with late frames."""
    f = Feed()
    f.past_grace()
    assert not f.poll(40)
    assert not any(f.poll() for _ in range(20))


def test_a_few_scattered_late_frames_are_not_enough():
    f = Feed()
    f.past_grace()
    for i in range(120):  # 4 minutes, a late frame every 10 s
        assert not f.poll(1 if i % 5 == 0 else 0)


def test_late_on_most_polls_but_only_a_few_frames_is_not_enough():
    f = Feed()
    f.past_grace()
    assert not any(f.poll(1) for _ in range(8))  # 8 late in 16 s: under MIN_LATE


def test_pausing_and_unpausing_doesnt_count():
    """The user's point: unpausing can hitch, then plays smoothly."""
    f = Feed()
    f.past_grace()
    assert not f.poll(2)
    assert not any(f.poll(5, paused=True) for _ in range(5))  # paused
    assert not f.poll(20)  # the hitch on unpausing
    assert not f.poll(4)   # still settling
    assert not any(f.poll() for _ in range(10))  # and then smooth
    assert not f.fb.done


def test_after_a_pause_a_gpu_that_cant_keep_up_still_falls_back():
    f = Feed()
    f.past_grace()
    f.poll(paused=True)
    f.poll(20)  # settling
    f.poll(20)
    fired = [f.poll(4) for _ in range(6)]
    assert True in fired


def test_a_seek_doesnt_count():
    f = Feed()
    f.past_grace()
    assert not f.poll(3)
    assert not f.poll(3)
    assert not f.poll(25, seek_to=1800.0)  # jumped ahead: the window starts over
    assert not f.poll(5)                   # settling
    assert not any(f.poll() for _ in range(10))
    assert not f.fb.done


def test_late_frames_sums_drops_and_delayed():
    mpv = LowSpecMpv()
    mpv.props.update({"frame-drop-count": 5, "vo-delayed-frame-count": 1})
    assert hdr_lowspec.late_frames(mpv) == 6
    del mpv.props["vo-delayed-frame-count"]
    assert hdr_lowspec.late_frames(mpv) is None


# --- the watcher ------------------------------------------------------------

class WatchedMpv(LowSpecMpv):
    def read_state(self):
        return {"time_pos": 5.0, "duration": 100.0, "pause": False,
                "idle": False, "events": []}

    def is_alive(self):
        return True

    def choose_full_subtitles(self, slang):
        return None


def _tick(w, s, n=1):
    for _ in range(n):
        with w._lock:
            w._tick(s)


def test_watcher_falls_back_to_audio_sync_when_frames_are_late(tmp_path, monkeypatch):
    monkeypatch.setattr(hdr_lowspec.FallbackWatch, "GRACE_S", 0.0)
    monkeypatch.setattr(playback, "LATE_CHECK_S", 0.0)
    db = str(tmp_path / "w.db")
    init_db(db)
    mpv = WatchedMpv()
    mpv.props.update({"frame-drop-count": 0, "vo-delayed-frame-count": 0})
    w = PlaybackWatcher(mpv, db, poll_s=3600, hdr=LowSpecSwitcher(can=False))
    s = PlaybackSession(title_id=1, type="movie")
    w.start(s, hdr_checked=True, low_spec=True, low_spec_applied=True)
    _tick(w, s, 2)
    mpv.props["frame-drop-count"] = 30  # one burst: not enough
    _tick(w, s)
    assert ("set", "video-sync", "audio") not in mpv.calls
    for _ in range(5):                  # late on every poll: falls back
        mpv.props["frame-drop-count"] += 4
        _tick(w, s)
    assert mpv.calls.count(("set", "video-sync", "audio")) == 1
    for _ in range(5):
        mpv.props["frame-drop-count"] += 10
        _tick(w, s)
    assert mpv.calls.count(("set", "video-sync", "audio")) == 1  # once
    w.end()


def test_watcher_reads_no_counters_without_low_spec(tmp_path):
    db = str(tmp_path / "w.db")
    init_db(db)

    class Strict(WatchedMpv):
        def get_property(self, name):
            assert name not in hdr_lowspec.COUNTERS
            return super().get_property(name)

    mpv = Strict()
    w = PlaybackWatcher(mpv, db, poll_s=3600, hdr=LowSpecSwitcher(can=False))
    s = PlaybackSession(title_id=1, type="movie")
    w.start(s, hdr_checked=True)
    _tick(w, s, 3)
    w.end()


def test_watcher_applies_low_spec_when_play_could_not_decide(tmp_path, monkeypatch):
    monkeypatch.setattr(hdr_lowspec.FallbackWatch, "GRACE_S", 0.0)
    monkeypatch.setattr(playback, "LATE_CHECK_S", 0.0)
    db = str(tmp_path / "w.db")
    init_db(db)
    mpv = WatchedMpv("pq", dv_profile=8)
    mpv.props.update({"frame-drop-count": 0, "vo-delayed-frame-count": 0})
    w = PlaybackWatcher(mpv, db, poll_s=3600, hdr=LowSpecSwitcher(can=False))
    s = PlaybackSession(title_id=1, type="movie")
    w.start(s, hdr_checked=False, low_spec=True)
    _tick(w, s, 2)  # the first tick sees it playing, the next checks HDR
    assert ("set", "vo", "gpu") in mpv.calls and mpv.fresh
    assert w._fallback is not None
    w.end()


# --- HdrSwitcher.output_hdr -------------------------------------------------

def test_output_hdr_reads_windows_hdr(tmp_path):
    db = _db(tmp_path)
    api = FakeApi(enabled=False)
    sw = HdrSwitcher(db, api)
    assert sw.output_hdr(DISPLAY) is False
    api.state = HdrState(supported=True, enabled=True, api="24H2", raw=0x30, mode=2)
    assert sw.output_hdr(DISPLAY) is True


def test_output_hdr_after_a_switch_and_without_an_api(tmp_path):
    db = _db(tmp_path)
    sw = HdrSwitcher(db, FakeApi(enabled=False))
    assert sw.video_loaded("pq", DISPLAY)
    assert sw.output_hdr(DISPLAY) is True
    sw.restore()
    assert HdrSwitcher(db, None).output_hdr(DISPLAY) is None
    assert HdrSwitcher(db, FakeApi(boom=True)).output_hdr(DISPLAY) is None


# --- the setting --------------------------------------------------------------

def test_setting_defaults_to_best_quality_and_validates(tmp_path):
    db = _db(tmp_path)
    assert view(db)["hdr_sdr_mode"] == "quality"
    assert not hdr_lowspec.enabled(db)
    assert update(db, {"hdr_sdr_mode": "low_spec"})["hdr_sdr_mode"] == "low_spec"
    assert hdr_lowspec.enabled(db)
    with pytest.raises(ValueError):
        update(db, {"hdr_sdr_mode": "fast"})


def test_a_short_hitch_while_a_button_is_up_is_still_short(tmp_path, monkeypatch):
    """The polls come 8 times as often then, and the fallback counts polls:
    a 1.5 s hitch near the end put the rest of the episode on audio sync."""
    monkeypatch.setattr(hdr_lowspec.FallbackWatch, "GRACE_S", 0.0)
    clock = [1000.0]
    monkeypatch.setattr(playback.time, "monotonic", lambda: clock[0])
    db = str(tmp_path / "w.db")
    init_db(db)
    mpv = WatchedMpv()
    pos = [5.0]
    mpv.read_state = lambda: {"time_pos": pos[0], "duration": 100.0, "pause": False,
                              "idle": False, "events": []}
    mpv.props.update({"frame-drop-count": 0, "vo-delayed-frame-count": 0})
    w = PlaybackWatcher(mpv, db, poll_s=3600, hdr=LowSpecSwitcher(can=False))
    s = PlaybackSession(title_id=1, type="movie")
    w.start(s, hdr_checked=True, low_spec=True, low_spec_applied=True)
    w._fallback = hdr_lowspec.FallbackWatch(now=lambda: clock[0])
    for i in range(160):  # 40 s, a poll every 0.25 s
        clock[0] += 0.25
        pos[0] += 0.25
        if 60 <= i < 66:
            mpv.props["frame-drop-count"] += 4
        _tick(w, s)
    assert ("set", "video-sync", "audio") not in mpv.calls
    w.end()
