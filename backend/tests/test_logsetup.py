"""Packaged-backend file logging: everything lands in the rotating log
under %LOCALAPPDATA%\\HomeMedia\\logs, including print() output and uncaught
exceptions, so a failed start on another PC leaves a trace.
"""

import logging
import sys
import threading

import pytest

from app import logsetup


@pytest.fixture
def isolated_logging(tmp_path, monkeypatch):
    """Point LOCALAPPDATA at tmp and restore global logging state after."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = logging.getLogger()
    saved = (
        root.handlers[:],
        root.level,
        sys.stdout,
        sys.stderr,
        sys.excepthook,
        threading.excepthook,
        logging.raiseExceptions,
        logging.getLogger("uvicorn.access").level,
    )
    yield tmp_path
    for h in root.handlers:
        h.close()
    (
        root.handlers[:],
        level,
        sys.stdout,
        sys.stderr,
        sys.excepthook,
        threading.excepthook,
        logging.raiseExceptions,
        access_level,
    ) = saved
    root.setLevel(level)
    logging.getLogger("uvicorn.access").setLevel(access_level)


def _read(path):
    for h in logging.getLogger().handlers:
        h.flush()
    return path.read_text(encoding="utf-8")


def test_log_file_in_localappdata(isolated_logging):
    path = logsetup.configure_file_logging()
    assert path == isolated_logging / "HomeMedia" / "logs" / "backend.log"
    logging.getLogger("app.main").info("hello from the app")
    text = _read(path)
    assert "backend starting" in text
    assert "hello from the app" in text


def test_print_and_stderr_are_captured(isolated_logging):
    path = logsetup.configure_file_logging()
    print("scraper chatter")
    sys.stderr.write("something went wrong\n")
    text = _read(path)
    assert "stdout: scraper chatter" in text
    assert "stderr: something went wrong" in text
    assert sys.stdout.isatty() is False


def test_uncaught_exceptions_are_logged(isolated_logging):
    path = logsetup.configure_file_logging()
    try:
        raise RuntimeError("boom at startup")
    except RuntimeError:
        sys.excepthook(*sys.exc_info())

    def worker():
        raise ValueError("boom in a thread")

    t = threading.Thread(target=worker, name="worker-1")
    t.start()
    t.join()
    text = _read(path)
    assert "boom at startup" in text
    assert "uncaught exception in thread worker-1" in text
    assert "boom in a thread" in text


def test_access_log_is_quiet(isolated_logging):
    path = logsetup.configure_file_logging()
    logging.getLogger("uvicorn.access").info('"GET /tmdb/poster/1 HTTP/1.1" 200')
    logging.getLogger("uvicorn.error").error("bind failed")
    text = _read(path)
    assert "/tmdb/poster/1" not in text
    assert "bind failed" in text
