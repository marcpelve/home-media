"""Playback endpoints.

Mounted at /play in main.py. Launch mpv (online URL or local file), control
it (pause/resume/seek/quit), read back position, and persist progress to the
local watch_progress source of truth.

These are sync endpoints: MpvClient methods block on the IPC pipe, and
FastAPI runs sync endpoints in a worker thread.

When /play names the title (title_id, type, season, episode), the backend's
playback watcher (app/playback.py) saves progress and notices the end of the
file; /play/position then reports the watcher's state, including "ended",
without touching the pipe. /play/progress stays for older frontends.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app import watch
from app.display import app_screen_index
from app.mpv import MpvClient, MpvError
from app.playback import COMPLETE_FRACTION, PlaybackSession, PlaybackWatcher
from app.routers.settings import playback_mode
from app.sync import push_key_for

router = APIRouter(prefix="/play", tags=["play"])


class PlayRequest(BaseModel):
    url: str | None = None
    file_path: str | None = None
    start_seconds: float | None = None
    # The title being played. Optional so an older frontend still plays (it
    # just gets no backend tracking). Round 2's language choice reads these
    # too.
    title_id: int | None = None
    type: str | None = None
    season: int | None = None
    episode: int | None = None


class SeekRequest(BaseModel):
    seconds: float


class ProgressRequest(BaseModel):
    title_id: int
    type: str | None = None
    season: int | None = None
    episode: int | None = None


def _client(request: Request) -> MpvClient:
    return request.app.state.mpv


def _watcher(request: Request) -> PlaybackWatcher | None:
    return getattr(request.app.state, "watcher", None)


def _target(req: PlayRequest) -> str:
    target = req.url or req.file_path
    if not target:
        raise HTTPException(status_code=400, detail="url or file_path required")
    return target


def _safe_position(client: MpvClient) -> dict:
    try:
        return client.read_position()
    except MpvError:
        return {"time_pos": None, "duration": None, "pause": None}


@router.post("")
def play(req: PlayRequest, request: Request):
    client = _client(request)
    target = _target(req)
    watcher = _watcher(request)
    # Save and close the previous session before loadfile replaces the
    # file; afterwards its final save would read the new file's position.
    if watcher is not None:
        watcher.end(save=True)
    # Open on the monitor the app is on, not always the primary, in the
    # playback mode chosen in Settings.
    client.ensure_running(screen=app_screen_index(),
                          mode=playback_mode(request.app.state.db_path))
    client.play(target)
    # Resume: seek to the saved position. A seek before the file loads is a
    # no-op in mpv, so wait for it to load first.
    if req.start_seconds and req.start_seconds > 0:
        client.wait_loaded()
        client.set_position(req.start_seconds)
    watched = watcher is not None and req.title_id is not None
    if watched:
        watcher.start(PlaybackSession(req.title_id, req.type, req.season,
                                      req.episode))
    request.app.state.play_watched = watched
    return {"playing": target, "position": _safe_position(client)}


@router.get("/position")
def position(request: Request):
    watcher = _watcher(request)
    if watcher is not None and getattr(request.app.state, "play_watched", False):
        # The watcher polls mpv itself; this read never touches the pipe.
        return watcher.state()
    client = _client(request)
    if not client.is_alive():
        return {"playing": False}
    return {"playing": True, **_safe_position(client)}


@router.post("/pause")
def pause(request: Request):
    _client(request).pause()
    return {"paused": True}


@router.post("/resume")
def resume(request: Request):
    _client(request).resume()
    return {"paused": False}


@router.post("/seek")
def seek(req: SeekRequest, request: Request):
    _client(request).set_position(req.seconds)
    return {"seeked_to": req.seconds}


def _position_to_save(client: MpvClient) -> dict | None:
    """The position to store: live from mpv, else the last one read.

    mpv may already be gone (closed with its own keys) or idle after the end
    of the file; then the live read has no time_pos, and the last position
    seen during playback (polled every 2 s by the Now Playing screen) is used.
    None when there is nothing to save. Storing a missing position as 0 used
    to wipe the saved resume point when Stop was pressed after mpv closed.
    """
    pos = _safe_position(client) if client.is_alive() else {}
    if pos.get("time_pos") is None:
        pos = getattr(client, "last_position", None) or {}
    return pos if pos.get("time_pos") is not None else None


@router.post("/progress")
def save_progress(req: ProgressRequest, request: Request):
    client = _client(request)
    pos = _position_to_save(client)
    if pos is None:
        return {"saved": False}
    position_ms = int((pos.get("time_pos") or 0) * 1000)
    duration_ms = int((pos.get("duration") or 0) * 1000)
    completed = duration_ms > 0 and position_ms >= COMPLETE_FRACTION * duration_ms
    row = watch.upsert_progress(
        request.app.state.db_path,
        req.title_id,
        position_ms,
        duration_ms,
        completed=completed,
        season=req.season,
        episode=req.episode,
        media_type=req.type,
    )
    # Debounced cloud push: one write per title per quiet period.
    pusher = getattr(request.app.state, "pusher", None)
    if pusher is not None:
        key = push_key_for(request.app.state.db_path, req.title_id,
                           row.get("type"))
        if key:
            pusher.schedule(key)
    return row


@router.post("/quit")
def quit(request: Request):
    watcher = _watcher(request)
    if watcher is not None:
        watcher.end(save=True)
    _client(request).stop()
    return {"stopped": True}
