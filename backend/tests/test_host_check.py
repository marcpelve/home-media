"""The backend answers only requests addressed to a local host name, so a
DNS-rebinding page (its own domain pointed at 127.0.0.1) can't read it."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.main
from app.main import _host_name


@pytest.fixture
def client(monkeypatch):
    # The real allow-list, without the "testserver" conftest adds.
    monkeypatch.setattr(app.main, "ALLOWED_HOSTS", {"127.0.0.1", "localhost", "[::1]"})
    return TestClient(app.main.app)


@pytest.mark.parametrize("host", [
    "127.0.0.1:8790",       # the webview, the shell's /shutdown, OAuth redirect
    "localhost:8790",
    "LOCALHOST:8790",
    "[::1]:8790",
    "127.0.0.1",
])
def test_local_hosts_are_answered(client, host):
    r = client.get("/health", headers={"host": host})
    assert r.status_code == 200


@pytest.mark.parametrize("host", [
    "evil.example:8790",          # a rebound DNS name
    "127.0.0.1.evil.example",
    "localhost.evil.example:8790",
    "",
])
def test_other_hosts_are_refused(client, host):
    r = client.get("/health", headers={"host": host})
    assert r.status_code == 400
    assert r.json() == {"detail": "host not allowed"}


def test_host_name_strips_the_port():
    assert _host_name("127.0.0.1:8790") == "127.0.0.1"
    assert _host_name("[::1]:8790") == "[::1]"
    assert _host_name("Localhost") == "localhost"
