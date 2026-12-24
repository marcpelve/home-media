"""Shared pytest setup.

The app's HDR switcher must never touch a real display during tests:
build-test.bat runs them on the dev PC, where the Windows display API is
real. Every test gets an app whose switcher has no display API; the HDR
policy and structs are tested directly in test_hdr.py.

Nor may it use this checkout's own data, keys or Drive sign-in (_own_data).
"""
import dataclasses

import pytest


@pytest.fixture(autouse=True)
def _own_data(monkeypatch, tmp_path_factory):
    """TestClient(app) runs the app's real startup, which uses the checkout's
    data/ and backend/.env. Its background pull also reads data/storage (the
    local sync folder, relative to the working directory) and could write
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
