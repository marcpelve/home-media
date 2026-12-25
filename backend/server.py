"""Packaged backend entry point.

Starts the FastAPI app under uvicorn. Used by the PyInstaller bundle
(home-media.exe) and as a convenience for running the server directly.

Packaged builds log to %LOCALAPPDATA%\\HomeMedia\\logs\\backend.log (see
app/logsetup.py): the installed app has no console, so the file is the only
record of a failed start.

It takes the port before it loads the app: see listen().
"""

import logging
import os
import socket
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


def listen() -> socket.socket:
    """Take the port, before the slow part (importing the app, its startup).

    The page asks for /health from the moment it's there. Windows tries a
    closed port again only every 0.5 s, so the page noticed the backend that
    much too late. A request made from now on waits in line instead, and is
    answered the moment the app is ready.

    It also makes a second backend stop here, before it touches the database
    and the downloads of the first."""
    try:
        return socket.create_server((HOST, PORT), backlog=128)
    except OSError as e:
        # In use, or inside a range Windows keeps for itself (WinError 10013).
        log.critical("can't listen on http://%s:%s: %s", HOST, PORT, e)
        raise SystemExit(3)  # what uvicorn exits with for the same


def main() -> None:
    sock = listen()
    try:
        import uvicorn

        from app import tls
        tls.warm()  # reads the certificates while the rest is imported
        from app.main import app
    except BaseException:
        log.critical("backend failed to import", exc_info=True)
        raise

    class Server(uvicorn.Server):
        async def startup(self, sockets=None) -> None:
            await super().startup(sockets=sockets)
            # uvicorn doesn't say so for a socket it was given.
            logging.getLogger("uvicorn.error").info(
                "Uvicorn running on http://%s:%s (Press CTRL+C to quit)", HOST, PORT)

    log.info("serving on http://%s:%s", HOST, PORT)
    # log_config=None: keep the logging configured above instead of
    # uvicorn's console dictConfig. access_log=False: a line per poster and
    # per 2s player poll would drown everything else (log_level would
    # otherwise re-enable uvicorn.access at INFO).
    server = Server(uvicorn.Config(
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
    server.run(sockets=[sock])
    log.info("backend stopped")


if __name__ == "__main__":
    main()
