"""Shared pytest setup.

The app's HDR switcher must never touch a real display during tests:
build-test.bat runs them on the dev PC, where the Windows display API is
real. Every test gets an app whose switcher has no display API; the HDR
policy and structs are tested directly in test_hdr.py.

Nor may it use this checkout's own data, keys or Drive sign-in (_own_data).

Most tests start the app, so what starting costs is paid hundreds of times.
_fast_start takes out two parts of it that no test is about.

A run of the whole folder uses several processes when pytest-xdist is there
(requirements-dev.txt); without it, one. `-n 0` always uses one.
"""
import contextlib
import dataclasses
import functools
import os
import sqlite3

import httpx
import pytest


@pytest.hookimpl(tryfirst=True)  # before xdist reads the option
def pytest_cmdline_main(config):
    opt = config.option
    if (config.pluginmanager.hasplugin("xdist") and opt.numprocesses is None
            and not hasattr(config, "workerinput")  # this is one of the processes
            and not opt.usepdb and all(os.path.isdir(a) for a in config.args)):
        # One per core, but each has to import the app first: with more than
        # 8, starting them takes longer than they save.
        opt.numprocesses = min(8, os.cpu_count() or 1)
        opt.dist = "worksteal"


@pytest.fixture(scope="session", autouse=True)
def _fast_start():
    """Certificates: every httpx client reads the whole list again, and the
    app has several. No test makes a real TLS connection, so one is enough.
    Databases: SQLite waits for the disk after every write, for a power cut.
    A test's database is thrown away."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(httpx._transports.default, "create_ssl_context",
                   functools.lru_cache(httpx._transports.default.create_ssl_context))
        connect = sqlite3.connect

        def quick(*args, **kwargs):
            conn = connect(*args, **kwargs)
            with contextlib.suppress(sqlite3.DatabaseError):  # damaged on purpose
                conn.execute("PRAGMA synchronous=OFF")
            return conn

        mp.setattr(sqlite3, "connect", quick)
        yield


@pytest.fixture(autouse=True)
def _own_data(monkeypatch, tmp_path_factory):
    """TestClient(app) runs the app's real startup, which uses the checkout's
    data/ and backend/.env. Its background pull also read data/storage (the
    local sync folder, until v0.5.1 the default without Drive) and could write
    what it found into a test's DB: on the dev PC a real show turned up in
    test_library (2026-12-23). In a checkout connected to Drive, a test could
    have pushed to it. So: an empty folder per test, and no keys."""
    import app.main
    root = tmp_path_factory.mktemp("app-data")
    monkeypatch.chdir(root)
    monkeypatch.setattr(app.main, "_config", dataclasses.replace(
        app.main._config,
        db_path=str(root / "home_media.db"),
        download_dir=str(root / "downloads"),
        poster_dir=str(root / "posters"),
        mpv_path="",
        tmdb_read_access_token="", torbox_api_key="", trakt_client_id=""))


@pytest.fixture(autouse=True)
def _no_real_hdr_switching(monkeypatch):
    import app.main
    monkeypatch.setattr(app.main, "default_api", lambda: None)


@pytest.fixture(autouse=True)
def _testclient_host(monkeypatch):
    """TestClient sends Host: testserver; the app only accepts local hosts
    (main.reject_foreign_hosts). test_host_check.py removes it again."""
    import app.main
    monkeypatch.setattr(app.main, "ALLOWED_HOSTS", app.main.ALLOWED_HOSTS | {"testserver"})
