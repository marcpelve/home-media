"""Unit tests for app.mpv using an in-memory transport (no real mpv binary).

The real pipe + real mpv binary path is covered by e2e_mpv.py; here the
transport seam is faked so command routing and lifecycle can be tested
deterministically.
"""

import json
import queue
import time

import pytest

from app.mpv import DEFAULT_MODE, PLAYBACK_MODES, MpvClient, MpvError


class InMemoryTransport:
    """Fake transport: a write produces a reply; read_line pops it."""

    def __init__(self, responder):
        self._responder = responder
        self._queue: queue.Queue = queue.Queue()

    def connect(self):
        pass

    def write(self, data: bytes):
        reply = self._responder(data)
        if reply is not None:
            self._queue.put(reply)

    def read_line(self, timeout: float) -> bytes | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        pass


def make_responder(seen):
    state = {"pause": False, "time-pos": 0.0, "duration": 12.0}

    def responder(raw):
        msg = json.loads(raw)
        cmd = msg.get("command", [])
        rid = msg.get("request_id")
        name = cmd[0]
        if name == "get_property":
            val = state.get(cmd[1], "property-not-found")
            reply = {"request_id": rid, "data": val, "error": "success"}
        elif name == "set_property":
            state[cmd[1]] = cmd[2]
            if cmd[1] == "time-pos":
                seen["pos"] = cmd[2]
            reply = {"request_id": rid, "error": "success"}
        elif name in ("loadfile", "quit"):
            reply = {"request_id": rid, "error": "success"}
        else:
            reply = {"request_id": rid, "error": "success"}
        return json.dumps(reply).encode() + b"\n"

    return responder


def _client():
    seen = {}
    client = MpvClient(transport=InMemoryTransport(make_responder(seen)))
    client.start(spawn=False)
    return client, seen


def test_get_property_round_trip():
    client, _ = _client()
    try:
        assert client.get_property("duration") == 12.0
        assert client.get_property("pause") is False
    finally:
        client.stop()


def test_set_position_delivers_value():
    client, seen = _client()
    try:
        client.set_position(4.5)
    finally:
        client.stop()
    assert seen.get("pos") == 4.5


def test_pause_resume():
    client, _ = _client()
    try:
        client.pause()
        assert client.get_property("pause") is True
        client.resume()
        assert client.get_property("pause") is False
    finally:
        client.stop()


def test_read_position_shape():
    client, _ = _client()
    try:
        pos = client.read_position()
    finally:
        client.stop()
    assert set(pos) == {"time_pos", "duration", "pause"}


def test_command_timeout_raises():
    # Responder that never replies -> command must time out.
    client = MpvClient(transport=InMemoryTransport(lambda raw: None))
    client.start(spawn=False)
    try:
        with pytest.raises(MpvError):
            client.command(["get_property", "duration"], timeout=0.3)
    finally:
        client.stop()


def test_a_timeout_names_the_command_but_not_the_link():
    """The error ends up in backend.log, and a TorBox link carries a token."""
    client = MpvClient(transport=InMemoryTransport(lambda raw: None))
    client.start(spawn=False)
    try:
        with pytest.raises(MpvError) as e:
            client.command(["loadfile", "https://cdn/f.mkv?token=abc123", "replace"], timeout=0.05)
    finally:
        client.stop()
    assert "loadfile" in str(e.value) and "token" not in str(e.value)


def test_every_mode_keeps_mpv_to_the_file_it_was_given():
    for mode in PLAYBACK_MODES:
        client = MpvClient(mpv_path="mpv.exe")
        client._mode = mode
        assert {"--ytdl=no", "--access-references=no"} <= set(client.launch_args())


def test_launch_args_include_base_and_default_mode():
    client = MpvClient(mpv_path="mpv.exe", socket_name="t")
    args = client.launch_args()
    assert args[:2] == ["mpv.exe", "--idle"]
    assert args[2].startswith("--input-ipc-server=")
    assert DEFAULT_MODE == "exclusive"
    for a in ("--hwdec=auto-safe", "--fs", "--d3d11-exclusive-fs=yes",
              "--video-sync=display-resample", "--interpolation",
              "--tscale=oversample"):
        assert a in args
    assert not any(a.startswith("--screen=") for a in args)


def test_windowed_mode_args():
    client, spawns = _spawn_counting_client()
    client.ensure_running(mode="windowed-resample")
    try:
        args = spawns[0]
        for a in ("--d3d11-exclusive-fs=no", "--d3d11-flip=no",
                  "--video-sync=display-resample", "--interpolation",
                  "--swapchain-depth=1"):
            assert a in args
    finally:
        client.stop()


def test_removed_kodi_mode_falls_back_to_default():
    # A saved "windowed-kodi" setting from before it was dropped.
    client, spawns = _spawn_counting_client()
    client.ensure_running(mode="windowed-kodi")
    try:
        assert client.mode == DEFAULT_MODE
    finally:
        client.stop()


def test_unknown_mode_falls_back_to_default():
    client, spawns = _spawn_counting_client()
    client.ensure_running(mode="nonsense")
    try:
        assert client.mode == DEFAULT_MODE
        assert "--d3d11-exclusive-fs=yes" in spawns[0]
    finally:
        client.stop()


def test_mode_change_restarts_mpv_and_keeps_screen():
    client, spawns = _spawn_counting_client()
    client.ensure_running(screen=1, mode="exclusive")
    client.ensure_running(screen=None, mode="exclusive")  # same: reuse
    assert len(spawns) == 1
    client.ensure_running(screen=None, mode="windowed-resample")
    try:
        assert len(spawns) == 2
        assert "--screen=1" in spawns[1]
        assert "--swapchain-depth=1" in spawns[1]
    finally:
        client.stop()


def test_every_mode_is_fullscreen_with_hwdec():
    for mode in PLAYBACK_MODES:
        client = MpvClient(mpv_path="mpv.exe")
        client._mode = mode
        args = client.launch_args()
        assert "--fs" in args and "--hwdec=auto-safe" in args


def test_launch_args_extra_args_come_last():
    # Extra args are appended after the defaults so they can override them.
    client = MpvClient(mpv_path="mpv.exe", extra_args=["--hwdec=no"])
    args = client.launch_args()
    assert args[-1] == "--hwdec=no"
    assert args.index("--hwdec=auto-safe") < args.index("--hwdec=no")


def _spawn_counting_client():
    spawns = []
    client = MpvClient(transport=InMemoryTransport(make_responder({})))
    client._spawn_process = lambda: spawns.append(client.launch_args())
    return client, spawns


def test_ensure_running_targets_screen():
    client, spawns = _spawn_counting_client()
    client.ensure_running(screen=2)
    try:
        assert "--screen=2" in spawns[0]
        # Not pinned: fullscreen must follow the window to another monitor.
        assert not any(a.startswith("--fs-screen") for a in spawns[0])
    finally:
        client.stop()


def test_ensure_running_restarts_on_a_different_screen_only():
    client, spawns = _spawn_counting_client()
    client.ensure_running(screen=0)
    client.ensure_running(screen=0)     # same screen: reuse
    client.ensure_running(screen=None)  # unknown screen: reuse
    assert len(spawns) == 1
    client.ensure_running(screen=1)     # moved: restart there
    try:
        assert len(spawns) == 2
        assert "--screen=1" in spawns[1]
    finally:
        client.stop()


def test_read_position_remembers_last_position_and_play_clears_it():
    client, _ = _client()
    try:
        assert client.last_position is None
        client.read_position()
        assert client.last_position["time_pos"] == 0.0
        client.play("x.mkv")
        assert client.last_position is None
    finally:
        client.stop()


class SlowSharedTransport(InMemoryTransport):
    """One shared reply stream, like the real pipe, with a little latency.

    Without the client lock, two threads' commands interleave: one thread
    reads the other's reply (buffered as an event) and the other waits for a
    reply that never comes.
    """

    def write(self, data: bytes):
        import time
        time.sleep(0.005)
        super().write(data)

    def read_line(self, timeout: float):
        import time
        time.sleep(0.002)
        return super().read_line(timeout)


def test_concurrent_commands_get_their_own_replies():
    """The watcher thread and the /play routes share one client (v0.3.0 item 6)."""
    import threading

    values = {f"p{i}": i for i in range(8)}

    def responder(raw):
        msg = json.loads(raw)
        rid = msg["request_id"]
        cmd = msg["command"]
        if cmd[0] == "get_property":
            return json.dumps({"request_id": rid, "data": values.get(cmd[1]),
                               "error": "success"}).encode() + b"\n"
        return json.dumps({"request_id": rid, "error": "success"}).encode() + b"\n"

    client = MpvClient(transport=SlowSharedTransport(responder))
    client.start(spawn=False)
    results, errors = {}, []

    def worker(name):
        try:
            for _ in range(5):
                got = client.command(["get_property", name], timeout=1.0)["data"]
                results.setdefault(name, []).append(got)
        except Exception as e:  # a crossed reply shows up as a timeout
            errors.append(repr(e))

    threads = [threading.Thread(target=worker, args=(n,)) for n in values]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    client.stop()
    assert errors == []
    for name, val in values.items():
        assert results[name] == [val] * 5


def test_read_state_reports_idle_and_drains_events():
    events = [{"event": "end-file", "reason": "eof"}]
    state = {"time-pos": None, "duration": 1300.0, "pause": False, "idle-active": True}

    def responder(raw):
        msg = json.loads(raw)
        rid = msg["request_id"]
        cmd = msg["command"]
        out = b""
        while events:  # an unsolicited event line arrives before the reply
            out += json.dumps(events.pop(0)).encode() + b"\n"
        if cmd[0] == "get_property":
            val = state.get(cmd[1])
            if val is None:
                reply = {"request_id": rid, "error": "property unavailable"}
            else:
                reply = {"request_id": rid, "data": val, "error": "success"}
        else:
            reply = {"request_id": rid, "error": "success"}
        return out + json.dumps(reply).encode() + b"\n"

    class LineTransport(InMemoryTransport):
        def write(self, data):
            for line in self._responder(data).split(b"\n"):
                if line:
                    self._queue.put(line)

    client = MpvClient(transport=LineTransport(responder))
    client.start(spawn=False)
    try:
        st = client.read_state()
        assert st["idle"] is True
        assert st["time_pos"] is None and st["duration"] == 1300.0
        assert {"event": "end-file", "reason": "eof"} in st["events"]
        assert client.read_state()["events"] == []
    finally:
        client.stop()


class NextFile(InMemoryTransport):
    """mpv with a file playing, asked to open another one."""

    def __init__(self, opens_after):
        self.opens_after, self.asked, self.pending = opens_after, 0, [
            {"event": "end-file", "reason": "eof"}]  # the old file's, not seen yet
        super().__init__(lambda raw: None)

    def write(self, data):
        msg = json.loads(data)
        lines = [self.pending.pop(0) for _ in range(len(self.pending))]
        reply = {"request_id": msg["request_id"], "error": "success", "data": None}
        if msg["command"][:2] == ["get_property", "duration"]:
            self.asked += 1
            reply["data"] = 1300.0  # the old file's at first
            if self.asked == self.opens_after:
                self.pending.append({"event": "file-loaded"})
        for line in (*lines, reply):
            self._queue.put(json.dumps(line).encode())


def test_wait_loaded_waits_for_the_new_file(monkeypatch):
    """Right after loadfile the duration is still the old file's: the resume
    point went nowhere and HDR was decided from the old file."""
    monkeypatch.setattr("app.mpv.time.sleep", lambda s: None)
    tr = NextFile(opens_after=3)
    client = MpvClient(transport=tr)
    client.start(spawn=False)
    try:
        client.play("next.mkv")
        assert client.wait_loaded(timeout=5) and tr.asked == 4
        # The old file's "eof" would have ended the tracking of this one.
        assert [e["event"] for e in client.drain_events()] == ["file-loaded"]
    finally:
        client.stop()


def test_wait_loaded_gives_up_when_mpv_is_closed():
    """It asked a closed mpv for 15 s, and everything waited."""
    client = MpvClient(transport=NextFile(opens_after=99))
    client.start(spawn=False)
    client.play("next.mkv")
    client.is_alive = lambda: False
    start = time.monotonic()
    assert client.wait_loaded() is False
    assert time.monotonic() - start < 5
    client.stop()
