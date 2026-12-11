"""Shared pytest setup.

The app's HDR switcher must never touch a real display during tests:
build-test.bat runs them on the dev PC, where the Windows display API is
real. Every test gets an app whose switcher has no display API; the HDR
policy and structs are tested directly in test_hdr.py.
"""
import pytest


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
