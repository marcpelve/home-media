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

from app.torbox import TorboxClient, TorboxError, pick_file

log = logging.getLogger("app.torbox")

router = APIRouter(prefix="/sources", tags=["torbox"])


class ResolveRequest(BaseModel):
    hash: str
    file_id: int | None = None
    # The episode being played, so a season pack resolves to the right file.
    season: int | None = None
    episode: int | None = None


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
        target = None
        if req.file_id is not None:
            target = next((f for f in files if f["file_id"] == req.file_id), None)
        if target is None:
            target = pick_file(files, req.season, req.episode)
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
