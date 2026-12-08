"""Offline library endpoints.

Mounted at /library in main.py. Lists the local library (downloaded content)
straight from the DB and resolves a local file path for playback. Works with
no internet.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from app import library as lib

router = APIRouter(prefix="/library", tags=["library"])


@router.get("")
async def list_library(request: Request):
    """Browsable local library, grouped by title, with playable file paths."""
    return lib.build_library(request.app.state.db_path)


@router.delete("/{tmdb_id}")
async def delete_library_title(request: Request, tmdb_id: int,
                               media_type: str | None = Query(None, alias="type")):
    """Remove a title from the library (hard delete).

    Cancels any in-progress downloads for it, then deletes its files and
    rows, so it no longer appears in the library.
    """
    mgr = request.app.state.downloads
    removed = mgr.remove_for_title(tmdb_id, media_type)
    return {"removed": removed}


@router.delete("/{tmdb_id}/seasons/{season}/episodes/{episode}")
async def delete_library_season_episode(request: Request, tmdb_id: int,
                                        season: int, episode: int):
    """Remove one episode of one season from the library (hard delete)."""
    mgr = request.app.state.downloads
    removed = mgr.remove_for_episode(tmdb_id, episode, season)
    return {"removed": removed}


@router.delete("/{tmdb_id}/episodes/{episode}")
async def delete_library_episode(request: Request, tmdb_id: int, episode: int):
    """Remove an episode whose season is unknown (hard delete).

    Only downloads stored before seasons were; it used to delete that
    episode number in every season.
    """
    mgr = request.app.state.downloads
    removed = mgr.remove_for_episode(tmdb_id, episode, None)
    return {"removed": removed}


@router.get("/file")
async def library_file(
    request: Request, tmdb_id: int, season: int | None = None, episode: int | None = None,
    media_type: str | None = Query(None, alias="type"),
):
    """Resolve the local file path for a title (movie) or episode (TV)."""
    fp = lib.local_file_for(request.app.state.db_path, tmdb_id, season=season,
                            episode=episode, media_type=media_type)
    if not fp:
        raise HTTPException(status_code=404, detail="No local file")
    return {"file_path": fp}
