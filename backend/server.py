"""Packaged backend entry point.

Starts the FastAPI app under uvicorn. Used by the PyInstaller bundle
(home-media.exe) and as a convenience for running the server directly.

Packaged builds log to %LOCALAPPDATA%\\HomeMedia\\logs\\backend.log (see
app/logsetup.py): the installed app has no console, so the file is the only
record of a failed start.
"""

import logging
import os
import sys

HOST = "127.0.0.1"
PORT = 8790

if getattr(sys, "frozen", False):
    # Must run before anything else is imported, so import errors in the app
    # itself are captured. It also replaces the None stdout/stderr that
    # windowed PyInstaller builds leave behind (uvicorn calls .isatty() on
    # them and would crash).
    from app.logsetup import configure_file_logging

    configure_file_logging()
else:
    # Direct `python server.py` runs: console logging, as before.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    logging.basicConfig(level=logging.INFO)

log = logging.getLogger("home_media.startup")


def main() -> None:
    try:
        import uvicorn

        from app import tls
        tls.warm()  # reads the certificates while the rest is imported
        from app.main import app
    except BaseException:
        log.critical("backend failed to import", exc_info=True)
        raise

    log.info("serving on http://%s:%s", HOST, PORT)
    # log_config=None: keep the logging configured above instead of
    # uvicorn's console dictConfig. Bind failures (port in use, or inside a
    # Windows reserved port range -> WinError 10013) are logged by uvicorn
    # before it exits. access_log=False: a line per poster and per 2s
    # player poll would drown everything else (log_level would otherwise
    # re-enable uvicorn.access at INFO).
    server = uvicorn.Server(uvicorn.Config(
        app,
        host=HOST,
        port=PORT,
        log_config=None,
        log_level="info",
        access_log=False,
    ))
    # Kept on the app so POST /shutdown can stop it gracefully: the lifespan
    # then saves the playing title, flushes Drive pushes and stops mpv,
    # which a hard kill from the shell skips (v0.3.0 item 8).
    app.state.server = server
    server.run()
    log.info("backend stopped")


if __name__ == "__main__":
    main()
