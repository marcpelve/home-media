"""Torbox resolve endpoint.

Mounted at /sources in main.py. POST /sources/resolve takes a hash, resolves it
against the debrid, and returns the account's files plus a real download URL
for the target file.
"""

from __future__ import annotations

import logging

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app import seasons
from app.torbox import TorboxClient, TorboxError, is_video, pick_file

log = logging.getLogger("app.torbox")

router = APIRouter(prefix="/sources", tags=["torbox"])


class ResolveRequest(BaseModel):
    hash: str
    file_id: int | None = None
    # The episode being played, so a season pack resolves to the right file.
    season: int | None = None
    episode: int | None = None
    # The title (v0.4.0): for anime, a pack's files are matched by every
    # numbering they may use (real season, absolute), not just S01E26.
    title_id: int | None = None
    type: str | None = None


async def _anime_numbers(request: Request, req: ResolveRequest) -> dict | None:
    """seasons.episode_numbers for an anime episode, else None. Cached TMDB
    data only in practice (the detail page loaded it); never raises."""
    if req.type != "tv" or not req.title_id or req.season is None or req.episode is None:
        return None
    try:
        tmdb = request.app.state.tmdb_client
        details = await tmdb.title_typed(req.title_id, "tv", need_imdb=False)
        if not seasons.is_anime(details):
            return None
        layout = (await seasons.season_layout(tmdb, request.app.state.db_path, details))["layout"]
        return seasons.episode_numbers(details, layout, req.season, req.episode)
    except Exception as e:
        log.warning("resolve: no anime numbering for tv %s: %s", req.title_id, e)
        return None


def _get_client(request: Request) -> TorboxClient:
    return request.app.state.torbox_client


@router.post("/resolve")
async def resolve(req: ResolveRequest, request: Request):
    client = _get_client(request)
    result = await client.resolve(req.hash)
    result["download_url"] = None

    # Attach a real download URL for the target file: the requested file_id
    # if given, else the episode's video file, else the largest video.
    if result.get("torrent_id") and result.get("files"):
        files = result["files"]
        if not any(is_video(f.get("name")) for f in files):
            result["error"] = "There's no video file in this torrent. Try another source."
            log.info("resolve %s: no video among its %d files", req.hash[:12], len(files))
            return result
        target = None
        if req.file_id is not None:
            target = next((f for f in files if f["file_id"] == req.file_id
                           and is_video(f.get("name"))), None)
        if target is None:
            target = pick_file(files, req.season, req.episode,
                               numbers=await _anime_numbers(request, req))
        if target is None:
            result["error"] = (f"This pack doesn't have S{req.season} E{req.episode} as a file. "
                               "Try another source.")
            log.info("resolve %s: pack without the episode (%d files)", req.hash[:12], len(files))
            return result
        result["file_id"] = target["file_id"]
        result["file_name"] = target.get("name")
        try:
            url = await client.request_download(result["torrent_id"], target["file_id"])
        except TorboxError as e:
            log.warning("resolve %s: requestdl failed: %s", req.hash[:12], e)
            result["error"] = e.reason
            url = None
        except httpx.HTTPError as e:
            log.warning("resolve %s: requestdl failed: %s", req.hash[:12], type(e).__name__)
            result["error"] = "Couldn't reach Torbox. Check your connection."
            url = None
        result["download_url"] = url
        if url is None and not result.get("error"):
            result["error"] = "Torbox didn't return a download link for this file."
    return result


# ---------------------------------------------------------------------------
# In-app auth (API key stored in the settings table)
# ---------------------------------------------------------------------------

class KeyRequest(BaseModel):
    key: str


@router.get("/status")
async def status(request: Request) -> dict:
    client = _get_client(request)
    return {"configured": client.is_configured()}


@router.post("/auth")
async def set_key(payload: KeyRequest, request: Request) -> dict:
    client = _get_client(request)
    key = payload.key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="key required")
    if not await client.validate(key):
        raise HTTPException(status_code=401, detail="invalid Torbox key")
    client.set_key(key)
    return {"configured": True}


@router.delete("/auth")
async def clear_key(request: Request) -> dict:
    client = _get_client(request)
    client.clear_key()
    return {"configured": False}
