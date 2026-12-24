"""Tests for app.routers.play: resume start-position passthrough to mpv."""

import pytest
from fastapi.testclient import TestClient

from app.db import init_db
from app.main import app
from app.routers import play as play_router


@pytest.fixture(autouse=True)
def _no_tmdb(monkeypatch):
    # /play looks up a title's original language; these tests never reach TMDB.
    monkeypatch.setattr(play_router, "_fetched_original_language", lambda *a: None)


class FakeMpv:
    """Records the calls the router makes; no real mpv."""

    def __init__(self):
        self.calls: list[tuple] = []
        self._pos = {"time_pos": 0.0, "duration": 60.0, "pause": False}
        self.alive = True
        self.last_position = None

    def ensure_running(self, screen=None, mode=None):
        self.calls.append(("ensure_running", screen, mode))

    def set_track_prefs(self, alang, slang):
        self.calls.append(("set_track_prefs", tuple(alang), tuple(slang)))
        return []

    def play(self, target):
        self.calls.append(("play", target))

    def set_position(self, seconds):
        self.calls.append(("set_position", seconds))

    def resume(self):
        self.calls.append(("resume",))

    def wait_loaded(self, timeout: float = 15.0):
        self.calls.append(("wait_loaded",))
        return True

    def read_position(self):
        return dict(self._pos)

    def is_alive(self):
        return self.alive

    def stop(self):
        self.calls.append(("stop",))


def test_play_with_start_position_seeks():
    with TestClient(app) as client:
        fake = FakeMpv()
        app.state.mpv = fake
        r = client.post("/play", json={"url": "http://x/v.mkv", "start_seconds": 42})
        assert r.status_code == 200
        assert ("play", "http://x/v.mkv") in fake.calls
        assert ("set_position", 42) in fake.calls
        # A seek before the file loads is a no-op, so it must follow the wait.
        play_i = fake.calls.index(("play", "http://x/v.mkv"))
        load_i = fake.calls.index(("wait_loaded",))
        seek_i = fake.calls.index(("set_position", 42))
        assert play_i < load_i < seek_i


def test_play_without_start_position_does_not_seek():
    with TestClient(app) as client:
        fake = FakeMpv()
        app.state.mpv = fake
        r = client.post("/play", json={"url": "http://x/v.mkv"})
        assert r.status_code == 200
        assert ("play", "http://x/v.mkv") in fake.calls
        assert not any(c[0] == "set_position" for c in fake.calls)


def test_play_zero_start_position_does_not_seek():
    with TestClient(app) as client:
        fake = FakeMpv()
        app.state.mpv = fake
        r = client.post("/play", json={"url": "http://x/v.mkv", "start_seconds": 0})
        assert r.status_code == 200
        assert not any(c[0] == "set_position" for c in fake.calls)


def test_save_progress_completes_at_threshold(tmp_path):
    db_path = tmp_path / "test.db"
    init_db(db_path)
    with TestClient(app) as client:
        fake = FakeMpv()
        app.state.mpv = fake
        app.state.db_path = str(db_path)
        # 55s of 60s = 91.7% -> at/over the 90% fraction -> completed.
        fake._pos = {"time_pos": 55.0, "duration": 60.0, "pause": False}
        r = client.post("/play/progress", json={"title_id": 42})
        assert r.status_code == 200
        assert r.json()["completed"] == 1


def test_save_progress_not_complete_below_threshold(tmp_path):
    db_path = tmp_path / "test.db"
    init_db(db_path)
    with TestClient(app) as client:
        fake = FakeMpv()
        app.state.mpv = fake
        app.state.db_path = str(db_path)
        # 50s of 60s = 83.3% -> below the 90% fraction -> not completed.
        fake._pos = {"time_pos": 50.0, "duration": 60.0, "pause": False}
        r = client.post("/play/progress", json={"title_id": 42})
        assert r.status_code == 200
        assert r.json()["completed"] == 0


def test_save_progress_seek_back_keeps_completed(tmp_path):
    db_path = tmp_path / "test.db"
    init_db(db_path)
    with TestClient(app) as client:
        fake = FakeMpv()
        app.state.mpv = fake
        app.state.db_path = str(db_path)
        # Cross the threshold first -> completed.
        fake._pos = {"time_pos": 55.0, "duration": 60.0, "pause": False}
        assert client.post("/play/progress", json={"title_id": 42}).json()["completed"] == 1
        # Seek back below the threshold -> completed must stick.
        fake._pos = {"time_pos": 5.0, "duration": 60.0, "pause": False}
        r = client.post("/play/progress", json={"title_id": 42})
        assert r.status_code == 200
        assert r.json()["completed"] == 1
        assert r.json()["position_ms"] == 5000


def test_play_opens_mpv_on_the_apps_monitor(monkeypatch):
    monkeypatch.setattr("app.routers.play.app_monitor", lambda: (1, None))
    with TestClient(app) as client:
        fake = FakeMpv()
        app.state.mpv = fake
        r = client.post("/play", json={"url": "http://x/v.mkv"})
        assert r.status_code == 200
        assert fake.calls[0][:2] == ("ensure_running", 1)


def test_play_uses_the_saved_playback_mode(monkeypatch, tmp_path):
    monkeypatch.setattr("app.routers.play.app_monitor", lambda: (None, None))
    db_path = tmp_path / "test.db"
    init_db(db_path)
    with TestClient(app) as client:
        fake = FakeMpv()
        app.state.mpv = fake
        app.state.db_path = str(db_path)
        client.post("/play", json={"url": "http://x/v.mkv"})
        assert fake.calls[0] == ("ensure_running", None, "exclusive")
        r = client.put("/settings", json={"playback_mode": "windowed-resample"})
        assert r.status_code == 200
        assert r.json()["playback_mode"] == "windowed-resample"
        client.post("/play", json={"url": "http://x/v.mkv"})
        assert fake.calls[-4] == ("ensure_running", None, "windowed-resample")


def test_invalid_playback_mode_is_rejected(tmp_path):
    db_path = tmp_path / "test.db"
    init_db(db_path)
    with TestClient(app) as client:
        app.state.db_path = str(db_path)
        r = client.put("/settings", json={"playback_mode": "bogus"})
        assert r.status_code == 400


def _progress_client(tmp_path):
    db_path = tmp_path / "test.db"
    init_db(db_path)
    return str(db_path)


def test_progress_after_mpv_closed_uses_last_position(tmp_path):
    # mpv closed with its own keys: the live read is gone, the last position
    # seen during playback is what gets saved.
    db = _progress_client(tmp_path)
    with TestClient(app) as client:
        fake = FakeMpv()
        fake.alive = False
        fake.last_position = {"time_pos": 1234.5, "duration": 2700.0, "pause": False}
        app.state.mpv = fake
        app.state.db_path = db
        r = client.post("/play/progress", json={"title_id": 7, "type": "tv",
                                                "season": 1, "episode": 2})
        assert r.status_code == 200
        assert r.json()["position_ms"] == 1234500


def test_progress_with_no_position_does_not_overwrite(tmp_path):
    db = _progress_client(tmp_path)
    with TestClient(app) as client:
        fake = FakeMpv()
        app.state.mpv = fake
        app.state.db_path = db
        fake._pos = {"time_pos": 600.0, "duration": 2700.0, "pause": False}
        client.post("/play/progress", json={"title_id": 7, "type": "movie"})
        # mpv gone and nothing cached: the saved 600 s must survive.
        fake.alive = False
        fake.last_position = None
        r = client.post("/play/progress", json={"title_id": 7, "type": "movie"})
        assert r.json() == {"saved": False}
        r = client.get("/watch/progress/7?type=movie")
        assert r.json()["position_ms"] == 600000


def test_progress_idle_after_eof_uses_last_position(tmp_path):
    # mpv still running but idle (file ended): no live time_pos.
    db = _progress_client(tmp_path)
    with TestClient(app) as client:
        fake = FakeMpv()
        fake._pos = {"time_pos": None, "duration": None, "pause": None}
        fake.last_position = {"time_pos": 2650.0, "duration": 2700.0, "pause": False}
        app.state.mpv = fake
        app.state.db_path = db
        r = client.post("/play/progress", json={"title_id": 7, "type": "movie"})
        assert r.json()["completed"] == 1


class WatchedFakeMpv(FakeMpv):
    """FakeMpv that the playback watcher can poll; counts pipe reads."""

    def __init__(self):
        super().__init__()
        self.reads = 0

    def read_position(self):
        self.reads += 1
        return super().read_position()

    def read_state(self):
        self.reads += 1
        return {**self._pos, "idle": False, "events": []}


def _with_watcher(db):
    from app.playback import PlaybackWatcher
    fake = WatchedFakeMpv()
    app.state.mpv = fake
    app.state.db_path = db
    # poll_s is huge: the thread never ticks during the test.
    app.state.watcher = PlaybackWatcher(fake, db, poll_s=3600)
    return fake


def test_play_with_a_title_starts_a_watcher_session(tmp_path):
    db = _progress_client(tmp_path)
    with TestClient(app) as client:
        _with_watcher(db)
        r = client.post("/play", json={"url": "http://x/v.mkv", "title_id": 79744,
                                       "type": "tv", "season": 8, "episode": 10})
        assert r.status_code == 200
        assert app.state.watcher.active
        client.post("/play/quit")
        assert not app.state.watcher.active


def test_position_comes_from_the_watcher_without_reading_mpv(tmp_path):
    db = _progress_client(tmp_path)
    with TestClient(app) as client:
        fake = _with_watcher(db)
        client.post("/play", json={"url": "http://x/v.mkv", "title_id": 7,
                                   "type": "movie"})
        before = fake.reads
        r = client.get("/play/position")
        assert r.json()["playing"] is True and r.json()["ended"] is False
        assert fake.reads == before
        client.post("/play/quit")


def test_quit_saves_through_the_watcher(tmp_path):
    db = _progress_client(tmp_path)
    with TestClient(app) as client:
        fake = _with_watcher(db)
        client.post("/play", json={"url": "http://x/v.mkv", "title_id": 7,
                                   "type": "movie"})
        fake._pos = {"time_pos": 1500.0, "duration": 6000.0, "pause": False}
        client.post("/play/quit")
        r = client.get("/watch/progress/7?type=movie")
        assert r.json()["position_ms"] == 1500000
        assert ("stop",) in fake.calls


def test_play_without_a_title_keeps_the_old_position_route(tmp_path):
    """An older frontend sends no title: no session, live reads as before."""
    db = _progress_client(tmp_path)
    with TestClient(app) as client:
        fake = _with_watcher(db)
        client.post("/play", json={"url": "http://x/v.mkv"})
        assert not app.state.watcher.active
        r = client.get("/play/position")
        assert r.json()["playing"] is True and "ended" not in r.json()
        assert fake.reads >= 1
