"""Download management endpoints.

Mounted at /downloads in main.py. Start, list, and remove debrid file
downloads. POST /downloads/season downloads a season, the top source of
each episode (app/season_downloads.py); GET /downloads lists those jobs
under "seasons".
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.downloads import DownloadManager, DownloadRefused, NoSpace
from app.routers.sources import SourceQuery, get_sources
from app.routers.torbox import ResolveRequest, resolve
from app.season_downloads import SeasonJobs, Target

router = APIRouter(prefix="/downloads", tags=["downloads"])


class DownloadRequest(BaseModel):
    hash: str
    file_url: str
    title_id: int = 0
    type: str | None = None
    season: int | None = None
    episode: int | None = None
    size_bytes: int | None = None
    filename: str | None = None
    # An anime episode's numbers in its season layout (v0.4.0): file name
    # and labels only.
    display_season: int | None = None
    display_episode: int | None = None


class SeasonEpisode(BaseModel):
    season: int  # TMDB's numbers
    episode: int
    display_season: int | None = None  # an anime's numbers as shown
    display_episode: int | None = None


class SeasonRequest(BaseModel):
    title_id: int
    title: str = ""
    label: str = ""  # "Season 2", for the Downloads page
    episodes: list[SeasonEpisode]


def _get_manager(request: Request) -> DownloadManager:
    return request.app.state.downloads


def _get_jobs(request: Request) -> SeasonJobs:
    # main.py's lifespan creates it; an app set up without it (tests) gets
    # one on first use.
    jobs = getattr(request.app.state, "season_jobs", None)
    if jobs is None:
        jobs = request.app.state.season_jobs = SeasonJobs(_get_manager(request))
    return jobs


@router.post("")
async def start_download(req: DownloadRequest, request: Request):
    mgr = _get_manager(request)
    try:
        dl_id = mgr.start(
            req.hash,
            req.file_url,
            title_id=req.title_id,
            episode=req.episode,
            season=req.season,
            size_bytes=req.size_bytes,
            filename=req.filename,
            media_type=req.type,
            display_season=req.display_season,
            display_episode=req.display_episode,
        )
    except DownloadRefused as e:
        # The page shows the detail as it is.
        raise HTTPException(status_code=507 if isinstance(e, NoSpace) else 400, detail=str(e))
    return {"id": dl_id}


@router.get("")
async def list_downloads(request: Request):
    mgr = _get_manager(request)
    return {"downloads": mgr.list(), "seasons": _get_jobs(request).list()}


@router.post("/season")
async def download_season(req: SeasonRequest, request: Request):
    if not req.episodes:
        raise HTTPException(status_code=400, detail="no episodes")
    tid = req.title_id

    # The same steps as the detail page's one-click Download: the ranked
    # list (cached for 30 minutes, anime numbering included), then resolve.
    async def find_sources(season: int, episode: int) -> list[dict]:
        q = SourceQuery(season=season, episode=episode, media_type="tv")
        return (await get_sources(tid, q, request))["sources"]

    async def resolve_one(hash: str, season: int, episode: int) -> dict:
        return await resolve(ResolveRequest(hash=hash, season=season, episode=episode,
                                            title_id=tid, type="tv"), request)

    targets = [Target(e.season, e.episode, e.display_season, e.display_episode)
               for e in req.episodes]
    return _get_jobs(request).start(tid, req.title, req.label, targets,
                                    find_sources, resolve_one)


@router.delete("/season/{job_id}")
async def stop_season(job_id: int, request: Request):
    """Stop a running season download (what it started keeps downloading),
    or dismiss a finished one."""
    if not _get_jobs(request).remove(job_id):
        raise HTTPException(status_code=404, detail="season download not found")
    return {"deleted": job_id}


@router.delete("/{dl_id}")
async def delete_download(dl_id: int, request: Request):
    mgr = _get_manager(request)
    if not mgr.remove(dl_id):
        raise HTTPException(status_code=404, detail="download not found")
    return {"deleted": dl_id}
