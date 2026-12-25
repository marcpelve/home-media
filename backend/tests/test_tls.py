"""Every HTTP client shares one TLS context (app/tls.py)."""

import asyncio
import re
import ssl
from pathlib import Path

import httpx

from app import storage, tls
from app.tmdb import TmdbClient
from app.torbox import TorboxClient

APP = Path(__file__).resolve().parents[1] / "app"


def _context_of(client) -> ssl.SSLContext:
    return client._transport._pool._ssl_context


def test_it_checks_certificates_like_httpx_does():
    ours, theirs = tls.context(), httpx.create_ssl_context()
    assert ours.verify_mode == ssl.CERT_REQUIRED and ours.check_hostname
    assert ours.verify_flags == theirs.verify_flags
    assert ours.minimum_version == theirs.minimum_version
    assert ours.cert_store_stats() == theirs.cert_store_stats()
    assert ours.cert_store_stats()["x509_ca"] > 50


def test_clients_share_it(tmp_path):
    async def main():
        db = str(tmp_path / "x.db")
        async with TmdbClient("t", db) as tmdb, TorboxClient("k", db_path=db) as torbox:
            return [_context_of(tmdb._client), _context_of(torbox._client)]

    drive = storage.DriveBackend("token", "root")
    found = [*asyncio.run(main()), _context_of(drive.client), _context_of(drive.upload_client)]
    assert all(c is tls.context() for c in found)


def test_no_client_reads_the_certificates_itself():
    """A new httpx.Client(...) in the app has to pass verify=tls.context()."""
    calls = []
    for path in APP.rglob("*.py"):
        if "coco" in path.relative_to(APP).parts:
            continue
        for m in re.finditer(r"httpx\.(?:Async)?Client\([^)]*", path.read_text(encoding="utf-8")):
            calls.append((path.name, m.group()))
    assert len(calls) >= 9
    assert [c for c in calls if "verify=tls.context(" not in c[1]] == []


def test_a_proxy_from_the_environment_still_works(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    with httpx.Client(verify=tls.context()) as c:
        transport = c._transport_for_url(httpx.URL("https://example.com/"))
        assert transport is not c._transport
        assert transport._pool._ssl_context is tls.context()


def test_the_protocol_list_is_set_once(monkeypatch):
    """httpcore sets it for every connection; see _set_alpn_once."""
    calls = []

    class Ctx:
        def set_alpn_protocols(self, protocols):
            calls.append(list(protocols))

    ctx = Ctx()
    tls._set_alpn_once(ctx)
    ctx.set_alpn_protocols(["http/1.1"])
    ctx.set_alpn_protocols(["http/1.1"])
    assert calls == [["http/1.1"]]
    ctx.set_alpn_protocols(["http/1.1", "h2"])
    assert calls[-1] == ["http/1.1", "h2"]


def test_a_failure_is_not_kept(monkeypatch):
    monkeypatch.setattr(tls, "_context", None)
    real = httpx.create_ssl_context

    def broken():
        raise OSError("no certificates")

    monkeypatch.setattr(httpx, "create_ssl_context", broken)
    try:
        tls.context()
    except OSError:
        pass
    else:
        raise AssertionError("no error")
    monkeypatch.setattr(httpx, "create_ssl_context", real)
    assert isinstance(tls.context(), ssl.SSLContext)
