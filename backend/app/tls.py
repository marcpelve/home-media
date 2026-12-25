"""The one TLS context every HTTP client in the app shares: httpx.Client(verify=tls.context()).

Without it, httpx makes one per client and reads the whole list of root
certificates each time. With the OpenSSL 3.0 in Python 3.12 (the releases)
that took 0.8 s of every launch on the HTPC, and again for each Drive
connection of a sync.
"""

import logging
import ssl
import threading

import certifi
import httpx

log = logging.getLogger("app.tls")

_ALPN = ["http/1.1"]  # what httpcore asks for without http2=True

_lock = threading.Lock()
_context: ssl.SSLContext | None = None


def context() -> ssl.SSLContext:
    """The shared context, made exactly as httpx makes its own (certifi's
    list, or SSL_CERT_FILE / SSL_CERT_DIR). A failure isn't kept."""
    global _context
    with _lock:
        if _context is None:
            ctx = httpx.create_ssl_context()
            _set_alpn_once(ctx)
            _context = ctx
        return _context


def _set_alpn_once(ctx: ssl.SSLContext) -> None:
    """httpcore sets the same protocol list again for every connection. In
    OpenSSL that frees the old list, which another thread may be copying for a
    connection of its own just then (Drive syncs run in several threads)."""
    ctx.set_alpn_protocols(_ALPN)
    real = ctx.set_alpn_protocols

    def set_alpn_protocols(protocols):
        if list(protocols) != _ALPN:
            real(protocols)

    ctx.set_alpn_protocols = set_alpn_protocols


def warm() -> None:
    """Make the context in the background while the app is imported: reading
    the certificates doesn't hold up other threads. Everything it needs is
    imported by now, since two threads importing at once can trip each other."""
    certifi.where()

    def run() -> None:
        try:
            context()
        except Exception:
            log.warning("couldn't read the certificates early", exc_info=True)

    threading.Thread(target=run, name="tls-warm", daemon=True).start()
