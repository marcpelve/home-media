"""mpv JSON-IPC wrapper.

Spawns mpv with --input-ipc-server pointing at a Windows pipe name, and talks
to it with newline-delimited JSON: send {"command": [...], "request_id": N},
receive {"request_id": N, "error": "success", ...}.

Commands are request/response and must go one at a time: MpvClient holds a
lock around each command (and around start/stop), because the /play routes
run in FastAPI's thread pool and the playback watcher (app/playback.py) polls
from its own thread. Without it two commands could interleave on the pipe and
take each other's replies (concurrent sync read+write on one named-pipe
handle is not allowed on Windows either). Reads use overlapped I/O so
each read has a timeout: mpv's IPC is single-threaded and can be busy for a
while (file load, seek), and it also interleaves unsolicited event lines
(start-file, file-loaded, ...) with replies, so a reply can arrive a read late.
command() therefore keeps reading until it gets the line carrying its own
request_id, buffering anything else as an event. A dead mpv yields EOF.

The OS pipe sits behind a transport seam so the routing can be unit-tested
with an in-memory transport; the real-binary path is e2e_mpv.py.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from ctypes import wintypes
from pathlib import Path
from typing import Protocol

from app import mpv_build

log = logging.getLogger("app.mpv")

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.restype = wintypes.HANDLE
_k32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
]
_k32.CreateEventW.restype = wintypes.HANDLE
_k32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL,
                              wintypes.LPCWSTR]
_k32.WaitForSingleObject.restype = wintypes.DWORD
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.GetOverlappedResult.restype = wintypes.BOOL
_k32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
                                     wintypes.LPDWORD, wintypes.BOOL]
_k32.CancelSynchronousIo.restype = wintypes.BOOL
_k32.CancelSynchronousIo.argtypes = [wintypes.HANDLE]
_k32.ResetEvent.restype = wintypes.BOOL
_k32.ResetEvent.argtypes = [wintypes.HANDLE]
_k32.ReadFile.argtypes = [
    wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD,
    ctypes.c_void_p,
]
_k32.WriteFile.argtypes = [
    wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD,
    ctypes.c_void_p,
]
_k32.CloseHandle.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [wintypes.HANDLE]

_INVALID_HANDLE = (1 << 64) - 1
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_FILE_FLAG_OVERLAPPED = 0x40000000
_WAIT_TIMEOUT = 0x00000102
_READ_CHUNK = 65536


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        # ULONG_PTR on 64-bit: must be pointer-sized, not DWORD, or the struct
        # is 4 bytes short and hEvent lands at the wrong offset (heap
        # corruption in ReadFile/GetOverlappedResult -> segfault).
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


# Arguments every launch gets.
# - hwdec=auto-safe: hardware decoding (d3d11va here) when it's known to work.
# - fs: start fullscreen.
# - ytdl, access-references: a "video" can really be a playlist, or point to
#   other files, and mpv opened those too. The app only ever plays one direct
#   link or file, so mpv opens nothing else and starts no yt-dlp. The cost: an
#   mkv that borrows its opening from another file plays without it.
BASE_ARGS = [
    "--hwdec=auto-safe",
    "--fs",
    "--ytdl=no",
    "--access-references=no",
]

# Playback timing modes (the `playback_mode` setting). Background: on a PC with
# monitors at different refresh rates, Windows' compositor runs at the highest
# rate, so a borderless-fullscreen mpv on a 60 Hz TV is paced at e.g. 160 Hz.
# See the project doc claude/kodi-player-deep-dive.md.
PLAYBACK_MODES: dict[str, list[str]] = {
    # Exclusive fullscreen takes the screen out of the compositor, so mpv gets
    # that display's real vsync. Display-synced timing plus interpolation then
    # gives the smoothest result. Tested smooth on the 60 Hz TV.
    "exclusive": [
        "--d3d11-exclusive-fs=yes",
        "--video-sync=display-resample",
        "--interpolation",
        "--tscale=oversample",
    ],
    # Fullscreen window: display-synced timing and interpolation with one
    # frame in flight; switching apps is instant. d3d11-flip=no (the older
    # copy presentation model) because with flip, mpv reads DXGI's "displayed
    # at" feedback, which through the compositor on a mixed-refresh PC covers
    # under half the frames on the slower monitor's timing; mpv then
    # "corrects" frames that weren't late (Mistimed/Delayed). Without the
    # feedback it ticks on its own clock like Kodi, which looked smoother in
    # testing. (A Kodi-style clock-timed window, video-sync=audio +
    # swapchain-depth=1, tested least smooth and was dropped, 2026-12-05.)
    "windowed-resample": [
        "--d3d11-exclusive-fs=no",
        "--d3d11-flip=no",
        "--video-sync=display-resample",
        "--interpolation",
        "--tscale=oversample",
        "--swapchain-depth=1",
    ],
}
DEFAULT_MODE = "exclusive"

# The buttons shown over the video (play next). Next to this file, in a
# release too (backend.spec).
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mpv_scripts",
                      "home_media.lua")


class MpvError(RuntimeError):
    """Raised when mpv replies with an error, times out, or IPC fails."""


class MpvMissing(MpvError):
    """There's no mpv to start. The message is shown to the user."""


def default_mpv_path() -> str:
    """For running from source: the pinned mpv if it was downloaded
    (desktop/scripts/mpv.cjs, any local build does it), else what's there."""
    pin = mpv_build.PIN
    pinned = (Path(__file__).resolve().parents[2] / "desktop" / ".mpv"
              / f"{pin['build']}-{pin['commit']}" / "mpv.exe")
    if os.name == "nt" and pinned.is_file():
        return str(pinned)
    found = shutil.which("mpv")
    if found:
        return found
    local = "C:/ai/mpv/mpv.exe"
    if os.path.exists(local):
        return local
    return "mpv"


class Transport(Protocol):
    """Byte-line transport MpvClient talks over (named pipe, or a test fake)."""

    def connect(self) -> None: ...
    def write(self, data: bytes) -> None: ...
    def read_line(self, timeout: float) -> bytes | None: ...
    def close(self) -> None: ...


class PipeTransport:
    """Windows named-pipe transport.

    A dedicated reader thread does the blocking overlapped reads and feeds a
    shared buffer; read_line() waits on it with a timeout. Doing the reads in
    the caller's thread with per-read events left the pipe half-cancelled after
    a timeout, so later reads never completed their event. Keeping every read
    in one thread keeps the pipe's I/O state consistent.
    """

    def __init__(self, pipe_path: str) -> None:
        self._pipe_path = pipe_path
        self._handle: wintypes.HANDLE | None = None
        self._buf = b""
        self._cond = threading.Condition()
        self._eof = False
        self._reader: threading.Thread | None = None

    def connect(self) -> None:
        for _ in range(100):
            h = _k32.CreateFileW(
                self._pipe_path, _GENERIC_READ | _GENERIC_WRITE, 0, None,
                _OPEN_EXISTING, _FILE_FLAG_OVERLAPPED, None,
            )
            if h is not None and h != _INVALID_HANDLE:
                self._handle = h
                break
            time.sleep(0.1)
        if self._handle is None:
            raise MpvError(f"could not open IPC pipe {self._pipe_path}")
        # Reset read state: a previous close() (e.g. from stop()) leaves _eof
        # set, which would make a fresh reader thread exit at once.
        self._buf = b""
        self._eof = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        while not self._eof:
            chunk = self._blocking_read()
            with self._cond:
                if chunk == b"":
                    self._eof = True
                else:
                    self._buf += chunk
                self._cond.notify_all()

    def _blocking_read(self) -> bytes:
        if self._handle is None:
            return b""
        ev = _k32.CreateEventW(None, True, False, None)
        buf = ctypes.create_string_buffer(_READ_CHUNK)
        ovl = _OVERLAPPED()
        ovl.hEvent = ev
        got = wintypes.DWORD()
        _k32.ReadFile(self._handle, buf, _READ_CHUNK, ctypes.byref(got),
                      ctypes.byref(ovl))
        _k32.WaitForSingleObject(ev, 0xFFFFFFFF)
        _k32.GetOverlappedResult(self._handle, ctypes.byref(ovl),
                                 ctypes.byref(got), False)
        _k32.CloseHandle(ev)
        return buf.raw[: got.value]

    def read_line(self, timeout: float) -> bytes | None:
        deadline = time.monotonic() + timeout
        with self._cond:
            while b"\n" not in self._buf and not self._eof:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(remaining)
            if b"\n" in self._buf:
                line, self._buf = self._buf.split(b"\n", 1)
                return line
            return None

    def write(self, data: bytes) -> None:
        sent = wintypes.DWORD()
        off = 0
        while off < len(data):
            ok = _k32.WriteFile(self._handle, data[off:], len(data) - off,
                                ctypes.byref(sent), None)
            if not ok or sent.value == 0:
                raise MpvError("failed writing to the mpv IPC pipe")
            off += sent.value

    def close(self) -> None:
        if self._handle is not None:
            _k32.CloseHandle(self._handle)
            self._handle = None
        with self._cond:
            self._eof = True
            self._cond.notify_all()


_SIGNS = re.compile(r"sign|song|forced|karaoke|lyric", re.I)
# mpv reports a track's language as the file has it: "en", "eng", "en-US".
_LANG_ALIASES = {"en": {"en", "eng"}, "ja": {"ja", "jpn"}, "es": {"es", "spa"},
                 "fr": {"fr", "fre", "fra"}, "de": {"de", "ger", "deu"},
                 "it": {"it", "ita"}, "pt": {"pt", "por"}, "ko": {"ko", "kor"}}


def _lang_matches(lang, wanted: set[str]) -> bool:
    if not lang:
        return False
    code = str(lang).lower().split("-")[0]
    return any(code in _LANG_ALIASES.get(w, {w}) for w in wanted)


def _sub_rank(track: dict) -> tuple:
    """Lower is better: full subtitles before signs/songs/forced tracks,
    then a track called "full", then the file's default, then file order."""
    title = track.get("title") or ""
    return (bool(track.get("forced")) or bool(_SIGNS.search(title)),
            "full" not in title.lower(), not track.get("default"), track.get("id") or 0)


class MpvClient:
    """Thin wrapper around an mpv child process using JSON IPC."""

    def __init__(
        self,
        mpv_path: str = "",
        socket_name: str = "",
        extra_args: list[str] | None = None,
        transport: Transport | None = None,
        config_dir: str = "",
    ) -> None:
        self._mpv_path = mpv_path or default_mpv_path()
        self._socket_name = socket_name or f"hm-mpv-{os.getpid()}"
        self._pipe_path = f"\\\\.\\pipe\\{self._socket_name}"
        self._extra_args = list(extra_args or [])
        self._config_dir = config_dir
        # Monitor index mpv was launched on (None = mpv's default).
        self._screen: int | None = None
        self._mode = DEFAULT_MODE
        self._transport = transport or PipeTransport(self._pipe_path)
        self._proc: subprocess.Popen | None = None
        self._running = False
        self._next_id = 0
        self._events: deque = deque()
        # RLock: stop() and ensure_running() call command()/start() while
        # already holding it.
        self._lock = threading.RLock()
        # Last position read while a file was playing. When mpv is closed
        # with its own keys (in exclusive fullscreen the app is hidden behind
        # it), it can't be asked any more, and this is what gets saved.
        self.last_position: dict | None = None
        # Set when a file changed options mpv only resets on a new launch
        # (hdr_lowspec: vo=gpu + the fast profile): the next ensure_running
        # restarts mpv, so the next file gets the normal options again.
        self._fresh_start_reason: str | None = None

    def start(self, spawn: bool = True, screen: int | None = None,
              mode: str | None = None) -> None:
        with self._lock:
            if self._running:
                return
            self._screen = screen
            if mode is not None:
                self._mode = mode if mode in PLAYBACK_MODES else DEFAULT_MODE
            if spawn:
                self._spawn_process()
            self._transport.connect()
            self._running = True
            self._fresh_start_reason = None
            if self._proc is not None:
                self._log_version()

    def ensure_running(self, screen: int | None = None,
                       mode: str | None = None) -> None:
        """Start mpv if needed, on monitor `screen` and in playback `mode`.

        mpv only reads --screen and the swapchain options when it creates its
        window, so a running mpv on a different monitor or in a
        different mode is restarted. None for either keeps the current value.
        """
        if mode is not None and mode not in PLAYBACK_MODES:
            mode = DEFAULT_MODE
        with self._lock:
            if self._running and self.is_alive():
                same_screen = screen is None or screen == self._screen
                same_mode = mode is None or mode == self._mode
                if same_screen and same_mode and not self._fresh_start_reason:
                    return
                log.info("restarting mpv: screen %s -> %s, mode %s -> %s%s",
                         self._screen, screen, self._mode, mode,
                         f" ({self._fresh_start_reason} was on)"
                         if self._fresh_start_reason else "")
            self.stop()
            self.start(screen=screen if screen is not None else self._screen,
                       mode=mode)

    @property
    def mode(self) -> str:
        return self._mode

    def mark_needs_fresh_start(self, reason: str) -> None:
        """The current file changed options that only a new launch resets;
        ensure_running restarts mpv before the next one."""
        with self._lock:
            self._fresh_start_reason = reason

    @property
    def needs_fresh_start(self) -> bool:
        return self._fresh_start_reason is not None

    def launch_args(self) -> list[str]:
        """The full mpv command line for the next spawn."""
        args = [self._mpv_path, "--idle",
                f"--input-ipc-server={self._pipe_path}", *BASE_ARGS,
                *PLAYBACK_MODES[self._mode]]
        if self._config_dir:
            # The app's own folder, normally empty, instead of the user's
            # %APPDATA%\mpv: a mpv.conf, keys or scripts there changed
            # playback in ways nobody saw (until 0.5.0). Not --no-config,
            # which also turns off mpv's shader cache; this keeps it.
            args.append(f"--config-dir={self._config_dir}")
        if self._screen is not None:
            # --screen alone: mpv places the window on that monitor before
            # going fullscreen, and fullscreen follows whichever monitor the
            # window is on (fs-screen defaults to "current"). --fs-screen=N
            # would pin every later fullscreen to N, so a window moved to
            # another monitor jumped back to the app's monitor on "f".
            args += [f"--screen={self._screen}"]
        if os.path.isfile(SCRIPT):
            args.append(f"--script={SCRIPT}")
        return args + self._extra_args

    def is_alive(self) -> bool:
        if self._proc is not None:
            return self._proc.poll() is None
        return self._running

    def stop(self) -> None:
        with self._lock:
            self._running = False
            if self._proc is not None:
                try:
                    self.command(["quit"], timeout=5)
                except Exception:
                    pass
            self._transport.close()
            if self._proc is not None:
                try:
                    self._proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                self._proc = None

    @property
    def mpv_path(self) -> str:
        """The mpv executable this client will launch (after fallbacks)."""
        return self._mpv_path

    def _log_version(self) -> None:
        try:
            version = self.command(["get_property", "mpv-version"], timeout=3).get("data")
        except MpvError as e:
            log.warning("couldn't read mpv's version: %s", e)
            return
        mpv_build.log_version(version)

    def _spawn_process(self) -> None:
        if self._config_dir:
            try:
                os.makedirs(self._config_dir, exist_ok=True)
            except OSError as e:  # mpv runs without it
                log.warning("couldn't create %s: %s", self._config_dir, e)
        try:
            self._proc = subprocess.Popen(
                self.launch_args(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError as e:
            log.error("no mpv at %r: %s", self._mpv_path, e)
            raise MpvMissing("The video player (mpv.exe) is missing. "
                             "Reinstall Home Media to put it back.") from e
        except OSError as e:
            log.error("could not start mpv at %r: %s", self._mpv_path, e)
            raise
        log.info("mpv started (pid %s, screen %s, mode %s): %s",
                 self._proc.pid, self._screen, self._mode, self._mpv_path)

    def command(self, cmd: list, timeout: float = 10.0) -> dict:
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            data = (json.dumps({"command": cmd, "request_id": rid}) + "\n").encode()
            self._transport.write(data)
            while True:
                line = self._transport.read_line(timeout)
                if line is None:
                    # Only its name: this ends up in backend.log, and a file
                    # to load can be a signed link.
                    raise MpvError(f"mpv command timed out: {cmd[0]}")
                msg = json.loads(line)
                if msg.get("request_id") == rid:
                    return msg
                self._events.append(msg)

    def set_track_prefs(self, alang: list[str], slang: list[str]) -> list[str]:
        """Audio/subtitle language preferences for the next file loaded.

        Set on every /play (English titles too), so one title's languages
        never carry over to the next. Also set here rather than at launch:
        subs-with-matching-audio=forced (no subtitles when the audio is
        already in the subtitle language, except forced "signs" tracks) and
        subs-fallback=no (no default-flagged subtitles in another language).
        A launch option mpv doesn't know stops mpv from starting at all; a
        rejected property only skips that preference. Returns the names of
        the properties mpv refused, for the log.
        """
        failed = []
        for name, value in (("alang", ",".join(alang)), ("slang", ",".join(slang)),
                            ("subs-with-matching-audio", "forced"),
                            ("subs-fallback", "no")):
            try:
                reply = self.command(["set_property", name, value])
            except MpvError:
                failed.append(name)
                continue
            if reply.get("error") not in (None, "success"):
                failed.append(name)
        return failed

    def play(self, url_or_path: str) -> None:
        self.last_position = None
        with self._lock:
            self.command(["loadfile", url_or_path, "replace"])
            # Up to here they are about the file before: its "eof" ended the
            # tracking of this one.
            self._events.clear()

    def set_position(self, seconds: float) -> None:
        self.command(["set_property", "time-pos", seconds])

    def choose_full_subtitles(self, slang: list[str]) -> str | None:
        """When the audio isn't in the subtitle language, pick a full
        subtitle track rather than a "Signs & Songs" one.

        Anime releases often carry two English tracks: "Signs & Songs"
        (flagged default + forced: only on-screen text and lyrics, for dub
        listeners) and "Full Subtitles". mpv's own choice follows the flags,
        so Japanese audio got signs only (the user, 2026-12-09). With audio
        already in the subtitle language, mpv's choice (forced signs) stays.
        Returns what changed, for the log, or None."""
        tracks = self.get_property("track-list") or []
        audio = next((t for t in tracks if t.get("type") == "audio" and t.get("selected")), None)
        langs = {lang.lower() for lang in slang}
        if audio and _lang_matches(audio.get("lang"), langs):
            return None
        subs = [t for t in tracks if t.get("type") == "sub" and _lang_matches(t.get("lang"), langs)]
        if len(subs) < 2:
            return None
        best = min(subs, key=_sub_rank)
        current = next((t for t in subs if t.get("selected")), None)
        if current is best:
            return None
        self.command(["set_property", "sid", best["id"]])
        return f"{(current or {}).get('title') or 'none'} -> {best.get('title') or best['id']}"

    def wait_loaded(self, timeout: float = 15.0) -> bool:
        """After play(): wait until the file is open. A seek before that is a
        no-op. The duration alone isn't enough: right after loadfile it can
        still be the previous file's, and so were the resume point and the
        HDR check now and then. file-loaded is about the new one (play()
        forgets older events)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self.is_alive():
            try:
                duration = self.get_property("duration")
                with self._lock:
                    loaded = any(e.get("event") == "file-loaded" for e in self._events)
                if loaded and duration is not None:
                    return True
            except MpvError:
                pass
            time.sleep(0.2)
        return False

    def get_property(self, name: str):
        reply = self.command(["get_property", name])
        if reply.get("error") != "success":
            raise MpvError(str(reply.get("error", "unknown error")))
        return reply.get("data")

    def set_property(self, name: str, value) -> None:
        reply = self.command(["set_property", name, value])
        if reply.get("error") != "success":
            raise MpvError(str(reply.get("error", "unknown error")))

    def pause(self) -> None:
        self.command(["set_property", "pause", True])

    def resume(self) -> None:
        self.command(["set_property", "pause", False])

    def read_position(self) -> dict:
        def _p(name: str):
            try:
                return self.get_property(name)
            except MpvError:
                return None

        # One lock for the three reads so they describe the same moment.
        with self._lock:
            pos = {
                "time_pos": _p("time-pos"),
                "duration": _p("duration"),
                "pause": _p("pause"),
            }
        if pos["time_pos"] is not None:
            self.last_position = dict(pos)
        return pos

    def read_state(self) -> dict:
        """Position plus idle state and the events seen since the last call.

        Used by the playback watcher. mpv only hands over events while a
        command waits for its reply (they are buffered in _events), so a
        regular poll is how end-file reaches the app. idle-active is true
        after a file ends (mpv runs with --idle, so the process stays alive
        with its window closed) and before anything has loaded.
        """
        with self._lock:
            pos = self.read_position()
            try:
                idle = bool(self.get_property("idle-active"))
            except MpvError:
                idle = None
            events = self.drain_events()
        return {**pos, "idle": idle, "events": events}

    def drain_events(self) -> list[dict]:
        with self._lock:
            out = list(self._events)
            self._events.clear()
        return out
