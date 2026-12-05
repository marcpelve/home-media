"""Unit tests for app.mpv using an in-memory transport (no real mpv binary).

The real pipe + real mpv binary path is covered by e2e_mpv.py; here the
transport seam is faked so command routing and lifecycle can be tested
deterministically.
"""

import json
import queue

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
