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

When HDR switching could apply (app/hdr.py), /play loads the file paused,
lets the switcher decide from the first frame's video params, waits for the
display to change mode after a switch, then unpauses.

Every /play also sets mpv's audio and subtitle languages for the file
(playback_languages): English audio and subtitles by default, the title's
original language first when it isn't English and "prefer original audio"
is on.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time

import anyio
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app import watch
from app.display import app_monitor
from app.mpv import MpvClient, MpvError, MpvMissing
from app.playback import COMPLETE_FRACTION, PlaybackSession, PlaybackWatcher
from app import hdr_lowspec
from app.routers.settings import language_settings, playback_mode
from app.sync import push_key_for

router = APIRouter(prefix="/play", tags=["play"])
log = logging.getLogger("app.play")

# TMDB's code for Cantonese is "cn" (not ISO); Cantonese tracks are tagged
# yue or as Chinese.
_TMDB_LANG = {"cn": ["zh", "yue"]}
# How long /play waits for TMDB when a title's details aren't cached yet.
_LOOKUP_TIMEOUT_S = 3.0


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


def _cached_original_language(db_path: str, tmdb_id: int, media_type: str) -> str | None:
    """original_language from the cached details, however old: a title's
    original language never changes, and the detail page cached it before
    Play was pressed."""
    prefix = "tv" if media_type == "tv" else "movie"
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("SELECT payload FROM tmdb_cache WHERE path = ?",
                           (f"{prefix}/{tmdb_id}",)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if row is None:
        return None
    try:
        return json.loads(row[0]).get("original_language")
    except (ValueError, AttributeError):
        return None


def _fetched_original_language(tmdb_client, tmdb_id: int, media_type: str) -> str | None:
    """Ask TMDB (through its cache) from this worker thread, briefly."""
    if tmdb_client is None:
        return None

    async def lookup():
        with anyio.fail_after(_LOOKUP_TIMEOUT_S):
            return await tmdb_client.title_typed(tmdb_id, media_type)

    data = anyio.from_thread.run(lookup)
    return (data or {}).get("original_language")


def playback_languages(db_path: str, tmdb_client, title_id: int | None,
                       media_type: str | None) -> dict:
    """{"alang": [...], "slang": [...]} for the title about to play.

    Audio: [original, audio_lang] when "prefer original audio" is on and the
    title's original language isn't audio_lang, else [audio_lang].
    Subtitles: [sub_lang]; mpv's subs-with-matching-audio=forced keeps them
    off when the audio is already in that language. Never blocks playback:
    an unknown title, no TMDB key, offline or a slow TMDB all give the
    default languages.
    """
    prefs = language_settings(db_path)
    audio, subs = prefs["audio_lang"], prefs["sub_lang"]
    alang = [audio]
    if prefs["prefer_original_audio"] and title_id is not None and media_type in ("movie", "tv"):
        original = _cached_original_language(db_path, title_id, media_type)
        if original is None:
            try:
                original = _fetched_original_language(tmdb_client, title_id, media_type)
            except Exception as e:  # offline, no key, timeout, not in a worker thread
                log.info("original language of %s:%s unknown (%s); playing %s audio",
                         media_type, title_id, type(e).__name__, audio)
                original = None
        if original and original != "xx" and original != audio:
            first = _TMDB_LANG.get(original, [original])
            alang = first + [audio]
    return {"alang": alang, "slang": [subs]}


# HDR switching before the film starts (app/hdr.py): /play loads the file
# paused, waits this long at most for the first frame's video params, and
# after a switch gives the display this long to change mode before
# unpausing. Otherwise that black landed about 2 s into the film, where the
# watcher used to make the switch. 1.5 s cut off the start on the dev
# monitor (the user's test); 1.75 s covers it.
_HDR_PARAMS_WAIT_S = 3.0
_HDR_SETTLE_S = 1.75


def _switch_hdr_before_start(client: MpvClient, hdr, display: str | None = None,
                             low_spec: bool = False) -> tuple[bool, bool]:
    """With the file loaded and paused, hand its transfer and display to the
    HDR switcher, then (low_spec: the setting is on) to hdr_lowspec, which
    lightens mpv's settings for an HDR video left on an SDR screen.

    Returns (decided, low_spec_applied). decided is True when the switcher
    decided (switched or not), so the watcher needn't check again; False
    when mpv gave no video params in time (the watcher then checks once it
    plays). display: the app's monitor (app_monitor), which mpv opens on;
    mpv's display-names is only a fallback, since it can still name the
    primary while paused. Never raises."""
    deadline = time.monotonic() + _HDR_PARAMS_WAIT_S
    transfer = None
    while True:
        try:
            params = client.get_property("video-params") or {}
            transfer = params.get("gamma") or params.get("transfer")
        except MpvError:
            transfer = None
        if transfer or time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    if not transfer:
        log.info("hdr: no video params within %.0f s; checking once it plays",
                 _HDR_PARAMS_WAIT_S)
        return False, False
    if display is None:
        try:
            names = client.get_property("display-names") or []
        except MpvError:
            names = []
        display = names[0] if names else None
    was_on = getattr(hdr, "switched", None)
    try:
        switched = hdr.video_loaded(transfer, display)
    except Exception as e:  # never stop playback over HDR
        log.warning("hdr check before play failed: %s", e)
        return False, False
    # Decided while still paused, so mpv's renderer change (a moment of
    # black) happens before the film, like the display switch.
    applied = low_spec and hdr_lowspec.maybe_apply(client, hdr, transfer, display, switched)
    # Also after going back to SDR for the next episode (it kept HDR on).
    if switched or (was_on and not getattr(hdr, "switched", None)):
        time.sleep(_HDR_SETTLE_S)
    return True, applied


def _safe_position(client: MpvClient) -> dict:
    try:
        return client.read_position()
    except MpvError:
        return {"time_pos": None, "duration": None, "pause": None}


@router.post("")
def play(req: PlayRequest, request: Request):
    target = _target(req)
    state = request.app.state
    nxt = getattr(state, "play_next", None)
    if nxt is not None:
        nxt.cancel()  # the user chose something: not the next episode
    with _START_LOCK:
        try:
            start_playback(state, target, req.start_seconds, req.title_id, req.type,
                           req.season, req.episode)
        except MpvMissing as e:
            raise HTTPException(status_code=503, detail=str(e))
    return {"playing": target, "position": _safe_position(_client(request))}


# One file starts at a time: /play, and play next's own thread.
_START_LOCK = threading.Lock()


def start_playback(state, target: str, start_seconds: float | None = None,
                   title_id: int | None = None, media_type: str | None = None,
                   season: int | None = None, episode: int | None = None,
                   handover: bool = False) -> None:
    """Load *target* into mpv and start watching it. handover: the next
    episode, right after the watcher let go of the last one; HDR is still on
    from it, if it was."""
    client, watcher = state.mpv, getattr(state, "watcher", None)
    # Save and close the previous session before loadfile replaces the
    # file; afterwards its final save would read the new file's position.
    if watcher is not None and not handover:
        watcher.end(save=True)
    # Open on the monitor the app is on, not always the primary, in the
    # playback mode chosen in Settings.
    screen, display = app_monitor()
    client.ensure_running(screen=screen, mode=playback_mode(state.db_path))
    langs = playback_languages(state.db_path, getattr(state, "tmdb_client", None),
                               title_id, media_type)
    refused = client.set_track_prefs(langs["alang"], langs["slang"])
    if refused:
        log.warning("mpv refused %s; track choice may differ", ", ".join(refused))
    log.info("languages for %s:%s: audio %s, subtitles %s", media_type, title_id,
             ",".join(langs["alang"]), ",".join(langs["slang"]))
    watched = watcher is not None and title_id is not None
    # Only a watched session switches HDR (the watcher switches it back).
    hdr = getattr(state, "hdr", None) if watched else None
    # Low spec (hdr_lowspec) also needs the paused first-frame check, with
    # HDR switching off too: that's when an HDR video stays on SDR.
    low_spec = hdr is not None and hdr_lowspec.enabled(state.db_path)
    pre_hdr = hdr is not None and (hdr.can_switch() or low_spec)
    hdr_checked = low_applied = False
    if pre_hdr:
        client.pause()  # load paused: decide HDR before the first frame plays
    try:
        client.play(target)
        loaded = True
        # Resume: seek to the saved position. A seek before the file loads is
        # a no-op in mpv, so wait for it to load first.
        if pre_hdr or (start_seconds and start_seconds > 0):
            loaded = client.wait_loaded()
        if start_seconds and start_seconds > 0:
            client.set_position(start_seconds)
        if pre_hdr and loaded:
            hdr_checked, low_applied = _switch_hdr_before_start(client, hdr, display,
                                                                low_spec)
    except Exception:
        if pre_hdr:
            hdr.restore()  # no session will end to switch it back
        raise
    finally:
        # Never leave a file paused: by the HDR check above, or because the
        # one before was (mpv keeps that from file to file).
        try:
            client.resume()
        except MpvError as e:
            log.warning("couldn't unpause: %s", e)
    if watched:
        watcher.start(PlaybackSession(title_id, media_type, season, episode),
                      hdr_checked=hdr_checked,
                      slang=langs["slang"], display=display,
                      low_spec=low_spec, low_spec_applied=low_applied)
    state.play_watched = watched


def saved_start_seconds(db_path: str, title_id: int, season: int, episode: int) -> float:
    """Where to resume an episode, like play.js savedStartSeconds: from the
    top when it's watched or barely started."""
    row = watch.get_progress(db_path, title_id, season, episode, "tv")
    if row and not row.get("completed") and (row.get("position_ms") or 0) > 30_000:
        return row["position_ms"] / 1000
    return 0.0


def play_next_episode(state, nxt, prepared, cancelled) -> None:
    """PlayNext's play(): runs on its thread. cancelled is set when the user
    starts or stops something meanwhile."""
    with _START_LOCK:
        if cancelled.is_set():
            return
        if not state.mpv.is_alive():
            # Closed (X or q) just as it was about to start.
            state.watcher.end(save=False)
            return
        log.info("play next: starting %s", nxt.label)
        try:
            start_playback(state, prepared.target,
                           saved_start_seconds(state.db_path, nxt.title_id,
                                               nxt.season, nxt.episode),
                           nxt.title_id, "tv", nxt.season, nxt.episode, handover=True)
        except MpvMissing:
            raise
        except Exception:
            if state.mpv.is_alive():
                raise
            state.watcher.end(save=False)  # closed while it was opening
        finally:
            if cancelled.is_set():  # Stop was pressed while it was loading
                state.watcher.end(save=False)
                state.mpv.stop()


@router.post("/next")
def play_next(request: Request):
    """Now Playing's Next episode: starts it as soon as it's ready."""
    nxt = getattr(request.app.state, "play_next", None)
    if nxt is None or not nxt.press():
        raise HTTPException(status_code=409, detail="There's no next episode yet")
    return {"starting": True}


@router.get("/position")
def position(request: Request):
    watcher = _watcher(request)
    if watcher is not None and getattr(request.app.state, "play_watched", False):
        # The watcher polls mpv itself; this read never touches the pipe.
        # "playing_now" and "next" let Now Playing follow from one episode to
        # the next (app/play_next.py).
        out, session = watcher.state(), watcher.session
        if session is not None:
            out["playing_now"] = {"title_id": session.title_id, "type": session.type,
                                  "season": session.season, "episode": session.episode}
        nxt = getattr(request.app.state, "play_next", None)
        if nxt is not None:
            out.update(nxt.info())
        return out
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
    watcher = _watcher(request)
    if watcher is not None and getattr(request.app.state, "play_watched", False):
        # The watcher knows what is playing. The caller may not: play next
        # moves on without it, and the new episode's position would be saved
        # to the old one.
        watcher.save_now()
        return {"saved": True}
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
    nxt = getattr(request.app.state, "play_next", None)
    if nxt is not None:
        nxt.cancel()
    watcher = _watcher(request)
    if watcher is not None:
        watcher.end(save=True)
    _client(request).stop()
    return {"stopped": True}
