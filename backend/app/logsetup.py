"""File logging for the packaged backend.

The installed app runs the backend with no console: PyInstaller's windowed
build leaves sys.stdout/stderr as None and the Tauri shell discards the
child's output. Without a log file, a startup failure (an import error, a
port that can't be bound, a missing mpv) is invisible - which is exactly
what made the "backend won't start on another PC" report undiagnosable.

configure_file_logging() sends the root logger, uvicorn's loggers, stray
print()/stderr output and uncaught exceptions (main thread and worker
threads) to a rotating file: %LOCALAPPDATA%\\HomeMedia\\logs\\backend.log.

Used by server.py (the packaged entry point) only. Dev runs via the uvicorn
CLI keep normal console logging.
"""

import logging
import logging.handlers
import os
import platform
import sys
import threading
from pathlib import Path

from app import build_info

LOG_FILE_NAME = "backend.log"
LOG_FORMAT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"
# ~2 MB x 4 files keeps a few days of history without growing unbounded.
MAX_BYTES = 2_000_000
BACKUP_COUNT = 3

log = logging.getLogger("home_media.startup")


def log_dir() -> Path:
    """%LOCALAPPDATA%\\HomeMedia\\logs (created on demand).

    Deliberately does not import app.config: if config itself fails to
    import, that failure still has to land in the log.
    """
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Local"
    d = root / "HomeMedia" / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


class _StreamToLogger:
    """File-like object forwarding complete lines to a logger.

    Catches print() and library writes to stdout/stderr (Cocoscrapers
    prints) that would otherwise vanish.
    """

    def __init__(self, logger: logging.Logger, level: int) -> None:
        self._logger = logger
        self._level = level
        self._buf = ""

    def write(self, s: str) -> int:
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._logger.log(self._level, line.rstrip())
        return len(s)

    def flush(self) -> None:
        if self._buf.strip():
            self._logger.log(self._level, self._buf.rstrip())
        self._buf = ""

    def isatty(self) -> bool:
        # uvicorn and colorama probe this; None/False must not crash them.
        return False


def configure_file_logging(level: int = logging.INFO) -> Path:
    """Route all backend logging to the rotating log file. Returns its path."""
    path = log_dir() / LOG_FILE_NAME
    handler = logging.handlers.RotatingFileHandler(
        path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(LOG_FORMAT))

    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Per-request access lines (posters, 2s player polls) would drown out
    # everything else; errors still arrive via uvicorn.error.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    # A failing handler reports through sys.stderr, which is redirected
    # into logging below - never let that recurse.
    logging.raiseExceptions = False

    sys.stdout = _StreamToLogger(logging.getLogger("stdout"), logging.INFO)
    sys.stderr = _StreamToLogger(logging.getLogger("stderr"), logging.ERROR)

    def _excepthook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            return
        log.critical("uncaught exception", exc_info=(exc_type, exc, tb))

    def _thread_excepthook(args):
        if args.exc_type is SystemExit:
            return
        log.critical(
            "uncaught exception in thread %s",
            getattr(args.thread, "name", "?"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook

    log.info(
        "---- backend starting: build=[%s] pid=%s python=%s frozen=%s exe=%s os=%s",
        build_info.describe(build_info.BUILD),
        os.getpid(),
        platform.python_version(),
        getattr(sys, "frozen", False),
        sys.executable,
        platform.platform(),
    )
    return path
