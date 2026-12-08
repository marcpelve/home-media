"""HDR switching for HDR videos (v0.3.0 item 11, app/hdr.py).

The policy (HdrSwitcher) is tested with a fake display API; the Win32
structures are checked against wingdi.h's sizes (they're passed to
user32 by pointer, so a wrong size or field order fails silently); the
watcher hands each session's transfer and display over once, and switches
back when the session ends.
"""

import ctypes
import sqlite3

import pytest

from app import hdr
from app.db import init_db
from app.hdr import HdrState, HdrSwitcher
from app.playback import PlaybackSession, PlaybackWatcher

DISPLAY = "\\\\.\\DISPLAY1"


class FakeApi:
    def __init__(self, supported=True, enabled=False, api="24H2", fail_set=False, boom=False):
        self.state = HdrState(supported=supported, enabled=enabled, api=api, raw=0x30, mode=0)
        self.fail_set, self.boom = fail_set, boom
        self.sets = []

    def hdr_state(self, display):
        if self.boom:
            raise OSError(87, "bad parameter")
        return self.state if display == DISPLAY else None

    def set_hdr(self, display, on, api=None):
        self.sets.append((display, on, api))
        if self.fail_set:
            return False
        self.state.enabled = on
        return True


def _db(tmp_path):
    db = str(tmp_path / "h.db")
    init_db(db)
    return db


def _marker(db):
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (hdr.MARKER,)).fetchone()
    conn.close()
    return row[0] if row else None


def _set(db, key, value):
    conn = sqlite3.connect(db)
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()


# --- Win32 structure sizes (wingdi.h) ----------------------------------------

@pytest.mark.parametrize("struct,size", [
    (hdr.DEVICE_INFO_HEADER, 20),
    (hdr.PATH_SOURCE_INFO, 20),
    (hdr.PATH_TARGET_INFO, 48),
    (hdr.PATH_INFO, 72),
    (hdr.MODE_INFO, 64),
    (hdr.SOURCE_DEVICE_NAME, 84),
    (hdr.GET_ADVANCED_COLOR_INFO, 32),
    (hdr.SET_ADVANCED_COLOR_STATE, 24),
    (hdr.GET_ADVANCED_COLOR_INFO_2, 36),
    (hdr.SET_HDR_STATE, 24),
])
def test_struct_sizes_match_wingdi(struct, size):
    assert ctypes.sizeof(struct) == size


def test_device_info_type_numbers():
    # wingdi.h: GET_SDR_WHITE_LEVEL = 11, then four more before INFO_2.
    assert (hdr.GET_SOURCE_NAME, hdr.GET_ADVANCED_COLOR_INFO_TYPE,
            hdr.SET_ADVANCED_COLOR_STATE_TYPE, hdr.GET_ADVANCED_COLOR_INFO_2_TYPE,
            hdr.SET_HDR_STATE_TYPE) == (1, 9, 10, 15, 16)


def test_display_api_only_on_windows():
    # build-test.bat runs the tests on Windows, CI and the sandbox don't.
    import os
    api = hdr.default_api()
    if os.name == "nt":
        assert isinstance(api, hdr.WindowsDisplayApi)
    else:
        assert api is None


# --- The policy ---------------------------------------------------------------

def test_hdr_video_switches_the_display_on_and_back(tmp_path):
    db, api = _db(tmp_path), FakeApi()
    sw = HdrSwitcher(db, api)
    assert sw.video_loaded("pq", DISPLAY) is True
    assert api.sets == [(DISPLAY, True, "24H2")]
    assert _marker(db) == f"24H2|{DISPLAY}"
    sw.restore()
    assert api.sets[-1] == (DISPLAY, False, "24H2")
    assert _marker(db) is None
    sw.restore()  # nothing left to undo
    assert len(api.sets) == 2


def test_hlg_counts_as_hdr(tmp_path):
    api = FakeApi()
    assert HdrSwitcher(_db(tmp_path), api).video_loaded("hlg", DISPLAY)


@pytest.mark.parametrize("transfer", ["bt.1886", "srgb", "gamma2.2", None, ""])
def test_sdr_video_switches_nothing(tmp_path, transfer):
    api = FakeApi()
    assert HdrSwitcher(_db(tmp_path), api).video_loaded(transfer, DISPLAY) is False
    assert api.sets == []


def test_windows_hdr_already_on_is_left_alone(tmp_path):
    api = FakeApi(enabled=True)
    sw = HdrSwitcher(_db(tmp_path), api)
    assert sw.video_loaded("pq", DISPLAY) is False
    sw.restore()
    assert api.sets == []  # never switched it off either


def test_sdr_only_display_is_left_alone(tmp_path):
    api = FakeApi(supported=False)
    assert HdrSwitcher(_db(tmp_path), api).video_loaded("pq", DISPLAY) is False
    assert api.sets == []


def test_setting_off_switches_nothing(tmp_path):
    db, api = _db(tmp_path), FakeApi()
    _set(db, hdr.SETTING, "")
    assert HdrSwitcher(db, api).video_loaded("pq", DISPLAY) is False
    assert api.sets == []


def test_unknown_display_or_no_api(tmp_path):
    db = _db(tmp_path)
    assert HdrSwitcher(db, FakeApi()).video_loaded("pq", "\\\\.\\DISPLAY9") is False
    assert HdrSwitcher(db, FakeApi()).video_loaded("pq", None) is False
    assert HdrSwitcher(db, None).video_loaded("pq", DISPLAY) is False


def test_failed_switch_is_not_recorded(tmp_path):
    db, api = _db(tmp_path), FakeApi(fail_set=True)
    sw = HdrSwitcher(db, api)
    assert sw.video_loaded("pq", DISPLAY) is False
    assert _marker(db) is None
    sw.restore()
    assert api.sets == [(DISPLAY, True, "24H2")]  # no switch-off for a failed switch-on


def test_api_errors_never_raise(tmp_path):
    sw = HdrSwitcher(_db(tmp_path), FakeApi(boom=True))
    assert sw.video_loaded("pq", DISPLAY) is False


def test_legacy_api_is_used_to_switch_back(tmp_path):
    api = FakeApi(api="legacy")
    sw = HdrSwitcher(_db(tmp_path), api)
    sw.video_loaded("pq", DISPLAY)
    sw.restore()
    assert api.sets == [(DISPLAY, True, "legacy"), (DISPLAY, False, "legacy")]


def test_recover_undoes_a_switch_a_crash_left_on(tmp_path):
    db, api = _db(tmp_path), FakeApi()
    HdrSwitcher(db, api).video_loaded("pq", DISPLAY)   # then the app dies
    api2 = FakeApi(enabled=True)
    HdrSwitcher(db, api2).recover()                     # next launch
    assert api2.sets == [(DISPLAY, False, "24H2")]
    assert _marker(db) is None
    HdrSwitcher(db, api2).recover()                     # nothing more to do
    assert len(api2.sets) == 1


def test_hdr_setting_default_and_validation(tmp_path):
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as client:
        app.state.db_path = _db(tmp_path)
        assert client.get("/settings").json()["hdr_auto_switch"] is True
        assert client.put("/settings", json={"hdr_auto_switch": "yes"}).status_code == 400
        r = client.put("/settings", json={"hdr_auto_switch": ""})
        assert r.status_code == 200 and r.json()["hdr_auto_switch"] is False


# --- The watcher ----------------------------------------------------------------

class Mpv:
    def __init__(self, gamma="pq", names=(DISPLAY,)):
        self.props = {"video-params": {"pixelformat": "p010", "gamma": gamma},
                      "display-names": list(names)}
        self.states = []
        self.alive = True

    def is_alive(self):
        return self.alive

    def read_state(self):
        st = dict(self.states.pop(0)) if self.states else {"time_pos": 5.0, "duration": 100.0}
        st.setdefault("events", [])
        st.setdefault("idle", False)
        st.setdefault("pause", False)
        return st

    def get_property(self, name):
        return self.props[name]


class Switcher:
    def __init__(self):
        self.loaded, self.restores = [], 0

    def video_loaded(self, transfer, display):
        self.loaded.append((transfer, display))
        return True

    def restore(self):
        self.restores += 1


def _watch(tmp_path, mpv, sw):
    db = _db(tmp_path)
    w = PlaybackWatcher(mpv, db, poll_s=3600, hdr=sw)
    return w


def _tick(w, s):
    with w._lock:
        w._tick(s)


S = PlaybackSession(title_id=1, type="movie")


def test_watcher_hands_over_once_and_restores_at_the_end(tmp_path):
    mpv, sw = Mpv(), Switcher()
    w = _watch(tmp_path, mpv, sw)
    w.start(S)
    _tick(w, S)
    _tick(w, S)
    assert sw.loaded == [("pq", DISPLAY)]
    w.end()
    assert sw.restores == 1


def test_watcher_waits_for_video_params(tmp_path):
    mpv, sw = Mpv(gamma=None), Switcher()
    w = _watch(tmp_path, mpv, sw)
    w.start(S)
    _tick(w, S)
    assert sw.loaded == []          # not known yet: try again next poll
    mpv.props["video-params"]["gamma"] = "pq"
    _tick(w, S)
    assert sw.loaded == [("pq", DISPLAY)]


def test_watcher_restores_when_the_file_ends(tmp_path):
    mpv, sw = Mpv(), Switcher()
    w = _watch(tmp_path, mpv, sw)
    w.start(S)
    _tick(w, S)
    mpv.states.append({"time_pos": 99.0, "duration": 100.0, "idle": True,
                       "events": [{"event": "end-file", "reason": "eof"}]})
    _tick(w, S)
    assert sw.restores == 1 and not w.active


def test_watcher_checks_again_for_the_next_file(tmp_path):
    mpv, sw = Mpv(), Switcher()
    w = _watch(tmp_path, mpv, sw)
    w.start(S)
    _tick(w, S)
    w.start(PlaybackSession(title_id=2, type="movie"))   # ends the first: restore
    _tick(w, w._session)
    assert sw.loaded == [("pq", DISPLAY), ("pq", DISPLAY)]
    assert sw.restores == 1


def test_watcher_accepts_a_transfer_key(tmp_path):
    mpv, sw = Mpv(), Switcher()
    mpv.props["video-params"] = {"transfer": "hlg"}
    w = _watch(tmp_path, mpv, sw)
    w.start(S)
    _tick(w, S)
    assert sw.loaded == [("hlg", DISPLAY)]


def test_watcher_display_error_doesnt_hide_the_transfer(tmp_path):
    from app.mpv import MpvError

    class NoNames(Mpv):
        def get_property(self, name):
            if name == "display-names":
                raise MpvError("property unavailable")
            return super().get_property(name)

    sw = Switcher()
    w = _watch(tmp_path, NoNames(), sw)
    w.start(S)
    _tick(w, S)
    assert sw.loaded == [("pq", None)]


def test_watcher_gives_up_after_five_polls_and_says_so(tmp_path, caplog):
    import logging
    mpv, sw = Mpv(gamma=None), Switcher()
    w = _watch(tmp_path, mpv, sw)
    w.start(S)
    with caplog.at_level(logging.INFO, logger="app.playback"):
        for _ in range(6):
            _tick(w, S)
    assert sw.loaded == [(None, DISPLAY)]
    assert "mpv reported no transfer" in caplog.text
