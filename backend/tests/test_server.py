"""server.py takes the port before it loads the app: requests wait in line, and
a second backend stops before it touches anything. Run as real processes, on a
free port and with a data folder of their own."""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import app.main

BACKEND = Path(__file__).resolve().parents[1]

# argv: port, data folder. Stops after taking the port until it reads a line,
# which stands for an app that takes long to load.
RUN = """
import sys
from pathlib import Path
import app.config, app.hdr
port, data = int(sys.argv[1]), Path(sys.argv[2])
app.config._data_dir = lambda: data
app.config._env_path = lambda: data / ".env"
app.hdr.default_api = lambda: None
import server
server.PORT = port
take = server.listen
def listen():
    sock = take()
    print("listening", flush=True)
    sys.stdin.readline()
    return sock
server.listen = listen
server.main()
"""


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def start(tmp_path):
    started = []

    def run(port, name):
        data = tmp_path / name
        data.mkdir()
        p = subprocess.Popen(
            [sys.executable, "-c", RUN, str(port), str(data)], cwd=data, text=True,
            env={**os.environ,
                 "PYTHONPATH": os.pathsep.join([str(BACKEND), os.environ.get("PYTHONPATH", "")])},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        started.append(p)
        return p, data

    yield run
    for p in started:
        p.kill()
        p.communicate()


def _send(port, method, path):
    s = socket.create_connection(("127.0.0.1", port), timeout=60)
    s.sendall(f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
              "Content-Length: 0\r\nConnection: close\r\n\r\n".encode())
    return s


def _answer(s):
    with s:
        got = b"".join(iter(lambda: s.recv(4096), b""))
    head, _, body = got.partition(b"\r\n\r\n")
    assert b" 200 " in head.split(b"\r\n")[0], got
    return json.loads(body)


def test_a_request_waits_in_line_and_a_second_backend_stops(start):
    port = _free_port()
    first, _ = start(port, "first")
    assert first.stdout.readline() == "listening\n"
    waiting = _send(port, "GET", "/health")

    second, data = start(port, "second")
    _, said = second.communicate(timeout=60)
    assert second.returncode == 3
    assert f"can't listen on http://127.0.0.1:{port}" in said
    assert list(data.iterdir()) == []  # no database, no folders

    first.stdin.write("\n")
    first.stdin.flush()
    assert _answer(waiting)["app"] == "home-media"
    assert _answer(_send(port, "POST", "/shutdown")) == {"stopping": True}
    _, said = first.communicate(timeout=60)
    assert first.returncode == 0
    assert "Uvicorn running on" in said and "backend stopped" in said


def test_asked_to_stop_while_it_still_loads(start):
    """What the shell does when the window is closed that early: it asks and
    hangs up. The backend finishes loading, then stops by itself."""
    port = _free_port()
    p, _ = start(port, "data")
    assert p.stdout.readline() == "listening\n"
    _send(port, "POST", "/shutdown").close()
    p.stdin.write("\n")
    p.stdin.flush()
    _, said = p.communicate(timeout=60)
    assert p.returncode == 0, said
    assert "shutdown requested" in said and "backend stopped" in said


def test_health_says_when_it_is_stopping(monkeypatch):
    assert "stopping" not in app.main.health()

    class Server:
        should_exit = True

    monkeypatch.setattr(app.main.app.state, "server", Server(), raising=False)
    assert app.main.health()["stopping"] is True


def test_the_shell_knows_the_players_pipe():
    """The shell closes the mpv a dead backend left behind through its pipe
    (close_player in backend.rs), so both must name it the same way."""
    from app.mpv import MpvClient

    rust = (BACKEND.parent / "desktop/src-tauri/src/backend.rs").read_text(encoding="utf-8")
    assert r'r"\\.\pipe\hm-mpv-{backend_pid}"' in rust
    assert MpvClient(mpv_path="mpv")._pipe_path == rf"\\.\pipe\hm-mpv-{os.getpid()}"
