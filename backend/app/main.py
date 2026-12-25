"""home-media backend entry point.

Run with:
    .venv/Scripts/python -m uvicorn app.main:app --host 127.0.0.1 --port 8790
"""

import asyncio
import logging
import os
import re
import shutil
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import load_config
from app.db import init_db
from app.drive_auth import make_cloud_backend
from app import build_info, db_copies, memtrace, mpv_build
from app.sync import (BUSY, SHUTDOWN_FLUSH_BUDGET_S, SHUTDOWN_HTTP_TIMEOUT_S,
                      ProgressPusher, read_counts, run_full_sync,
                      startup_pull)
from app.tmdb import TmdbClient
from app.torbox import TorboxClient
from app.downloads import DownloadManager
from app.season_downloads import SeasonJobs
from app.skip_intro import SkipIntro, make_is_anime
from app.mpv import MpvClient
from app.hdr import HdrSwitcher, default_api
from app.play_next import PlayNext, make_plan, make_prepare
from app.playback import PlaybackWatcher
from app.trakt import TraktClient
from app.routers.tmdb import router as tmdb_router
from app.routers.sources import router as sources_router
from app.routers.torbox import router as torbox_router
from app.routers.downloads import router as downloads_router
from app.routers.play import play_next_episode, router as play_router
from app.routers.trakt import router as trakt_router
from app.routers.library import router as library_router
from app.routers.collection import router as collection_router
from app.routers.config import router as config_router
from app.routers.sync import router as sync_router
from app.routers.drive import router as drive_router
from app.routers.settings import auto_play_next, router as settings_router

log = logging.getLogger("app.main")

# Load config at import; the DB path drives startup init. Secrets here are
# only read, never logged.
_config = load_config()

# Cloud sync cadence: full push+pull every 5 min. The loop always runs;
# iterations with no connected backend (factory returns None) are skipped.
CLOUD_SYNC_INTERVAL_S = 300


def _log_loop_sync(result: dict) -> None:
    """One loop sync's outcome. Per-title push/pull failures come back in
    result["error"] rather than raising, so without this a title that keeps
    failing (a bad doc, a Drive quota) was silent (review 2026-12-08 §9).
    Clean runs aren't logged: every 5 minutes would drown the file."""
    error = result.get("error")
    if error == BUSY:
        # Sync now or a quit sync is running; the next tick catches up.
        log.debug("cloud sync tick skipped: %s", BUSY)
    elif error:
        log.warning("sync (loop): pushed=%s pulled=%s error=%s%s",
                    result.get("pushed", 0), result.get("pulled", 0), error,
                    read_counts(result))


async def _cloud_sync_loop(app: FastAPI) -> None:
    """Periodic full cloud sync (push + pull); failures are logged, never
    fatal.

    Each iteration builds a FRESH backend: the cached access token expires
    ~1h, so this long-lived loop must not reuse one backend (the factory
    also refreshes an expired token). None means Drive is not (yet)
    connected; skip the iteration and retry on the next tick.
    """
    while True:
        await asyncio.sleep(CLOUD_SYNC_INTERVAL_S)
        try:
            backend = await asyncio.to_thread(
                make_cloud_backend, app.state.db_path
            )
            if backend is None:
                continue
            result = await asyncio.to_thread(
                run_full_sync, backend, app.state.db_path, False)
            _log_loop_sync(result)
        except Exception as e:
            # Must never escape: an exception here ends the task, and cloud
            # sync would silently stop for the rest of the session.
            log.warning("cloud sync failed: %s", e)


async def _startup_sync(app: FastAPI) -> None:
    """Sign in to Drive and pull the newest docs, after the backend is up.

    Runs as a task started by the lifespan, so the backend answers (and the
    window shows Home from the local DB) straight away; it used to take
    ~5 s before the first request was served. The frontend polls
    GET /sync/startup and refreshes Home once if rows changed. Never raises.
    """
    state = app.state.startup_sync
    started = time.monotonic()
    try:
        backend = await asyncio.to_thread(make_cloud_backend, app.state.db_path)
        if backend is None:
            state["connected"] = False
            return
        changed, errors = await asyncio.to_thread(startup_pull, backend, app.state.db_path)
        state.update(changed=changed, error=errors[0] if errors else None)
        (log.warning if errors else log.info)(
            "startup pull: %d rows changed, %d errors, %.1fs",
            changed, len(errors), time.monotonic() - started)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        # Cloud sync is optional: an expired sign-in must not break anything.
        log.warning("startup cloud pull failed: %s", e)
        state["error"] = str(e)
    finally:
        state["done"] = True


# The first look comes after the busy start. Then often enough for an app that
# stays open for days, and for one that is always playing something.
COPY_FIRST_S = 30.0
COPY_EVERY_S = 1800.0


async def _daily_copy_loop(app: FastAPI) -> None:
    """One copy of the database a day (db_copies.py), but not during a film."""
    await asyncio.sleep(COPY_FIRST_S)
    while True:
        if not app.state.watcher.active:
            try:
                await asyncio.to_thread(db_copies.daily, app.state.db_path)
            except (sqlite3.Error, OSError) as e:
                # Damage is dealt with at the next start (db_copies.repair).
                log.warning("daily copy failed: %s: %s", type(e).__name__, e)
        await asyncio.sleep(COPY_EVERY_S)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # A missing or damaged DB is replaced first (db_copies.py); the page says so.
    app.state.database_repair = await asyncio.to_thread(db_copies.repair, _config.db_path)
    # Create the local DB (source of truth) on startup if it is absent.
    init_db(_config.db_path)
    # Create the TMDB client and store it on app state for routers.
    # Posters cache in their own folder, decoupled from the download dir.
    app.state.tmdb_client = TmdbClient(
        token=_config.tmdb_read_access_token,
        db_path=_config.db_path,
        poster_dir=_config.poster_dir,
    )
    pruned = await asyncio.to_thread(app.state.tmdb_client.prune_cache)
    if pruned:
        log.info("tmdb cache: removed %d old answers", pruned)
    # Torbox debrid client + download manager, stored for the /sources and
    # /downloads routers.
    app.state.torbox_client = TorboxClient(
        api_key=_config.torbox_api_key, db_path=_config.db_path
    )
    app.state.downloads = DownloadManager(
        db_path=_config.db_path, dest_dir=_config.download_dir
    )
    app.state.downloads.reset_interrupted()
    # Whole-season downloads (v0.4.0), stopped before the manager closes.
    app.state.season_jobs = SeasonJobs(app.state.downloads)
    # Local DB path for routers that persist (e.g. watch progress).
    app.state.db_path = _config.db_path
    # Download + poster dirs for the /config router (readout + clear cache).
    app.state.download_dir = _config.download_dir
    app.state.poster_dir = _config.poster_dir
    # mpv is spawned lazily on the first /play; stopped on shutdown.
    app.state.mpv = MpvClient(mpv_path=_config.mpv_path,
                              config_dir=str(Path(_config.db_path).resolve().parent / "mpv"))
    # Saves watch progress while mpv plays (started per play by /play). The
    # pusher is created further down, so it is looked up when needed.
    # Switches the display to HDR for HDR videos (Windows only), and undoes
    # a switch a crash left on.
    hdr_api = default_api()
    log.info("hdr: display switching %s", "available" if hdr_api else "unavailable")
    app.state.hdr = HdrSwitcher(_config.db_path, hdr_api)
    await asyncio.to_thread(app.state.hdr.recover)
    app.state.watcher = PlaybackWatcher(
        app.state.mpv, _config.db_path,
        get_pusher=lambda: getattr(app.state, "pusher", None),
        hdr=app.state.hdr,
    )
    # The next episode, offered over the video (app/play_next.py).
    app.state.play_next = PlayNext(
        app.state.mpv, asyncio.get_running_loop(), make_plan(app), make_prepare(app),
        lambda nxt, prepared, cancelled: play_next_episode(app.state, nxt, prepared, cancelled),
        autoplay=lambda: auto_play_next(app.state.db_path))
    app.state.play_next.watcher = app.state.watcher
    app.state.watcher.play_next = app.state.play_next
    app.state.watcher.skip_intro = SkipIntro(
        app.state.mpv, asyncio.get_running_loop(), make_is_anime(app))
    # Logged up front: a missing mpv otherwise only shows up as a failed
    # /play much later (it was never bundled before v0.2.2).
    mpv_path = app.state.mpv.mpv_path
    log.info(
        "data=%s db=%s downloads=%s mpv=%s (%s)",
        Path(_config.db_path).parent,
        _config.db_path,
        _config.download_dir,
        mpv_path,
        "found" if shutil.which(mpv_path) or os.path.isfile(mpv_path) else "NOT FOUND",
    )
    # Trakt client (device code flow) for watched tracking + sync.
    app.state.trakt = TraktClient(
        client_id=_config.trakt_client_id, db_path=_config.db_path
    )
    # Pusher takes a factory, not a backend: it outlives any single access
    # token (which expires ~1h) and gets a fresh one per push. It can always
    # be created; the factory returns None when not connected.
    app.state.pusher = ProgressPusher(
        _config.db_path,
        lambda: make_cloud_backend(_config.db_path),
        delay_s=30.0,
        # Closing the app: short Drive timeouts, no retry (sync.leave_sync).
        make_quick_backend=lambda t: make_cloud_backend(
            _config.db_path, timeout=httpx.Timeout(t)),
    )
    # Startup pull, in the background (see _startup_sync): the Drive sign-in
    # and reading the remote docs no longer hold up the first request.
    app.state.startup_sync = {"done": False, "connected": True, "changed": 0, "error": None}
    startup_task = asyncio.create_task(_startup_sync(app))
    # Always started: the loop builds a fresh backend each iteration, so a
    # Drive connection made after startup is picked up on the next tick.
    cloud_task = asyncio.create_task(_cloud_sync_loop(app))
    copies_task = asyncio.create_task(_daily_copy_loop(app))
    # Opt-in (HM_TRACEMALLOC=1): top allocation sites to backend.log.
    memtrace_task = asyncio.create_task(memtrace.run()) if memtrace.start() else None
    try:
        async with (
            app.state.tmdb_client,
            app.state.torbox_client,
            app.state.downloads,
            app.state.season_jobs,
            app.state.trakt,
        ):
            yield
    finally:
        # Save the playing title first (its push joins the pending ones),
        # then flush pending pushes before cancelling tasks so no progress
        # is lost. end() reads mpv over the pipe, so off the event loop.
        stop_start = time.monotonic()
        app.state.play_next.cancel()
        await asyncio.to_thread(app.state.watcher.end, True)
        # The shell kills the backend 5 s after asking it to stop, so this
        # flush has a budget: a write cut off between Drive's delete and
        # create would leave the title without a doc.
        await app.state.pusher.flush(
            budget_s=SHUTDOWN_FLUSH_BUDGET_S - (time.monotonic() - stop_start),
            timeout_s=SHUTDOWN_HTTP_TIMEOUT_S)
        cloud_task.cancel()
        startup_task.cancel()
        copies_task.cancel()
        if memtrace_task:
            memtrace_task.cancel()
    app.state.mpv.stop()


app = FastAPI(title="home-media", lifespan=lifespan)

# Browser origins allowed to call this API. The server binds 127.0.0.1 only,
# but that does NOT stop a web page open in any browser on this machine from
# sending requests to 127.0.0.1:8790 - with a wildcard, any site could change
# settings, start playback or trigger a sync. Only the Tauri webview and
# local dev servers are trusted.
ALLOWED_ORIGINS = [
    "tauri://localhost",  # Tauri v2 on macOS/Linux
    "http://tauri.localhost",  # Tauri v2 on Windows (WebView2, the default)
    "https://tauri.localhost",  # Windows with useHttpsScheme enabled
]
# Local dev servers (serve_nocache.py on :8791, the Tauri devUrl :5173, the
# backend's own pages on :8790). Any process on this machine can already
# reach the port directly, so trusting local origins adds no exposure.
ALLOWED_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
_ALLOWED_ORIGIN_RE = re.compile(ALLOWED_ORIGIN_REGEX)


def origin_allowed(origin: str) -> bool:
    return origin in ALLOWED_ORIGINS or bool(_ALLOWED_ORIGIN_RE.match(origin))


app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=ALLOWED_ORIGIN_REGEX,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Registered after CORSMiddleware, so it runs first (outermost).
@app.middleware("http")
async def reject_foreign_origins(request: Request, call_next):
    # CORS alone only stops a foreign page from READING responses: "simple"
    # cross-origin requests (e.g. a body-less POST /sync or /play/quit) are
    # still delivered and executed. Browsers attach Origin to every
    # cross-origin request, so refuse any request whose Origin is not ours.
    # Requests with no Origin header - CLI tools (trakt_auth.py), tests,
    # top-level navigations such as the Drive OAuth callback, <img> poster
    # loads - are unaffected.
    origin = request.headers.get("origin")
    if origin is not None and not origin_allowed(origin):
        # Logged: if the webview's origin ever changes, every request fails
        # this way and this line is the only clue.
        log.warning("refused %s %s from origin %s", request.method, request.url.path, origin)
        return JSONResponse({"detail": "origin not allowed"}, status_code=403)
    return await call_next(request)


# The Host the request was sent to, checked before anything else. The origin
# check above can't stop DNS rebinding: a page on evil.example whose DNS
# name is switched to 127.0.0.1 makes SAME-origin requests, which carry no
# Origin header on a GET, so it could read watch history or settings
# status. Such a request still names evil.example in its Host header, and
# everything that legitimately talks to the backend (the webview, the
# shell's /shutdown, the Drive OAuth redirect, scripts) uses 127.0.0.1 or
# localhost. Tests add "testserver", TestClient's default host.
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def _host_name(host_header: str) -> str:
    """The Host header without its port, lowercased ("[::1]:8790" -> "[::1]")."""
    host = host_header.strip().lower()
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if ":" in host else host


# Registered last, so it runs first (outermost).
@app.middleware("http")
async def reject_foreign_hosts(request: Request, call_next):
    host = request.headers.get("host", "")
    if _host_name(host) not in ALLOWED_HOSTS:
        log.warning("refused %s %s for host %r", request.method, request.url.path, host)
        return JSONResponse({"detail": "host not allowed"}, status_code=400)
    return await call_next(request)


app.include_router(tmdb_router)
app.include_router(torbox_router)
app.include_router(sources_router)
app.include_router(downloads_router)
app.include_router(play_router)
app.include_router(trakt_router)
app.include_router(library_router)
app.include_router(collection_router)
app.include_router(config_router)
app.include_router(sync_router)
app.include_router(drive_router)
app.include_router(settings_router)


@app.get("/health")
def health():
    # build: Settings > About compares it with the app's own (build_info.py).
    said = {"status": "ok", "app": "home-media", "build": build_info.BUILD}
    if getattr(getattr(app.state, "server", None), "should_exit", False):
        # About to stop: the shell must not settle for this one (lib.rs).
        said["stopping"] = True
    if getattr(app.state, "database_repair", None):
        said["database"] = app.state.database_repair  # the page tells the user
    return said


@app.get("/mpv")
def mpv_status():
    """Settings > About: which mpv is here, and if it's the one this version
    was built with (mpv_build.py)."""
    return mpv_build.status(app.state.mpv.mpv_path)


@app.post("/startup-timing")
async def startup_timing(request: Request):
    """The frontend reports how long launch took (ms since the window's page
    started loading): until the backend answered, and until Home was drawn.
    Logged so launches can be compared from backend.log."""
    try:
        body = await request.json()
        backend_ms = int(body.get("backend_ms"))
        home_ms = int(body.get("home_ms"))
    except (ValueError, TypeError, AttributeError):
        return JSONResponse({"error": "backend_ms and home_ms must be numbers"}, status_code=400)
    log.info("startup: backend answered after %d ms, Home drawn after %d ms", backend_ms, home_ms)
    return {"ok": True}


@app.post("/shutdown")
def shutdown():
    """Stop the server gracefully (the shell calls this before it exits).

    Loopback only, and the origin middleware rejects browser pages from
    elsewhere. Setting should_exit makes uvicorn finish in-flight requests
    and run the lifespan's shutdown (save, flush pushes, stop mpv). Without
    a server handle (tests, a dev uvicorn started from the command line)
    there's nothing to stop here.
    """
    server = getattr(app.state, "server", None)
    if server is None:
        return {"stopping": False}
    log.info("shutdown requested")
    server.should_exit = True
    return {"stopping": True}
