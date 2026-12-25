"""TMDB metadata endpoints.

Mounted at /tmdb in main.py. All data is served through TmdbClient which
handles caching, de-duplication, and rate-awareness.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.routers.library import _schedule_push
from app.seasons import AUTO, TMDB_ORDER, season_layout, store_choice
from app.tmdb import TmdbClient, saved_answers_first

router = APIRouter(prefix="/tmdb", tags=["tmdb"])


def get_tmdb_client(request: Request) -> TmdbClient:
    """Retrieve the TmdbClient instance stored on the app state."""
    return request.app.state.tmdb_client


def _ensure_configured(request: Request) -> None:
    """Raise 503 when no TMDB token is set (settings table or .env)."""
    if not get_tmdb_client(request).is_configured():
        raise HTTPException(status_code=503, detail="TMDB not configured")


MIN_POPULARITY = 1.0


@router.get("/search")
async def search(request: Request, q: str = Query(..., min_length=1)):
    _ensure_configured(request)
    client = get_tmdb_client(request)
    data = await client.search(q)
    data["movie"] = [m for m in data.get("movie", []) if m.get("popularity", 0) >= MIN_POPULARITY]
    data["tv"] = [t for t in data.get("tv", []) if t.get("popularity", 0) >= MIN_POPULARITY]
    return data


@router.get("/home")
async def home(request: Request):
    _ensure_configured(request)
    client = get_tmdb_client(request)
    with saved_answers_first():
        return await client.home()


@router.get("/popular")
async def popular(request: Request):
    _ensure_configured(request)
    client = get_tmdb_client(request)
    with saved_answers_first():
        return await client.popular()


@router.get("/latest")
async def latest(request: Request):
    _ensure_configured(request)
    client = get_tmdb_client(request)
    with saved_answers_first():
        return await client.latest()


@router.get("/anime")
async def anime(request: Request):
    """The Anime tab's rows: airing, popular, new, top (TmdbClient.anime)."""
    _ensure_configured(request)
    with saved_answers_first():
        return await get_tmdb_client(request).anime()


@router.get("/recommendations")
async def recommendations(request: Request):
    """Home's "Recommended for You" and "Because You Watched" rows, from
    TMDB's recommendations for the titles watched here (app.recommendations)."""
    _ensure_configured(request)
    from app import recommendations as recs
    with saved_answers_first():
        return await recs.build(request.app.state.db_path, get_tmdb_client(request))


@router.get("/categories")
async def categories(request: Request):
    _ensure_configured(request)
    client = get_tmdb_client(request)
    return await client.genres()


@router.get("/title/{tmdb_id}")
async def title(request: Request, tmdb_id: int, media_type: str = Query(None, alias="type")):
    _ensure_configured(request)
    client = get_tmdb_client(request)
    try:
        # Prefer the caller's known type (home cards carry media_type) so a tv
        # id that collides with a movie id is not mis-typed as a movie.
        if media_type in ("movie", "tv"):
            data = await client.title_typed(tmdb_id, media_type)
        else:
            data = await client.title(tmdb_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Title not found")
    # Persist durable metadata so the offline library can resolve this title.
    db_path = getattr(request.app.state, "db_path", None)
    if db_path:
        from app.library import upsert_title

        upsert_title(db_path, tmdb_id, data)
    if data.get("_type") == "tv":
        # Anime that TMDB lumps into one season get their real seasons
        # (app/seasons.py); every other show gets layout None, no requests.
        data = {**data, **await season_layout(client, db_path, data)}
    return data


class LayoutChoice(BaseModel):
    choice: str


@router.put("/layout/{tmdb_id}")
async def set_layout(request: Request, tmdb_id: int, req: LayoutChoice):
    """Choose how an anime's seasons are shown: "auto", "tmdb" or
    "group:<id>" (one of the title's layout_choices). Synced: the title doc
    carries it, so a push is scheduled. Returns the title's new layout."""
    _ensure_configured(request)
    choice = req.choice.strip()
    if not (choice in (AUTO, TMDB_ORDER) or (choice.startswith("group:") and len(choice) > 6)):
        raise HTTPException(status_code=400, detail="choice must be auto, tmdb or group:<id>")
    client = get_tmdb_client(request)
    try:
        data = await client.title_typed(tmdb_id, "tv", need_imdb=False)
    except Exception:
        raise HTTPException(status_code=404, detail="Title not found")
    db_path = request.app.state.db_path
    from app.library import upsert_title

    upsert_title(db_path, tmdb_id, data)  # the doc needs a title row to push
    store_choice(db_path, tmdb_id, choice)
    _schedule_push(request, db_path, tmdb_id, "tv")
    return await season_layout(client, db_path, data)


@router.get("/reviews/{tmdb_id}")
async def reviews(request: Request, tmdb_id: int):
    _ensure_configured(request)
    client = get_tmdb_client(request)
    try:
        return await client.reviews(tmdb_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Reviews not found")


@router.get("/poster/{tmdb_id}")
async def poster(request: Request, tmdb_id: int, size: str = Query("w342"), media_type: str = Query(None, alias="type")):
    """Serve the cached poster file; downloads + caches on miss."""
    _ensure_configured(request)
    client = get_tmdb_client(request)
    # Prefer the durable local poster_path (offline-safe); fall back to
    # fetching details, which needs the 7-day title cache or a live call.
    db_path = getattr(request.app.state, "db_path", None)
    poster_path = None
    if db_path:
        from app.library import local_poster_path

        poster_path = local_poster_path(
            db_path, tmdb_id,
            media_type if media_type in ("movie", "tv") else None)
    if poster_path is None:
        try:
            # TMDB shares numeric ids across media types; a movie-first lookup
            # can resolve a poster-less movie for a tv id (and vice versa).
            # Use the caller's type when provided, else the movie-then-tv probe.
            if media_type in ("movie", "tv"):
                details = await client.title_typed(tmdb_id, media_type)
            else:
                details = await client.title(tmdb_id)
        except Exception:
            raise HTTPException(status_code=404, detail="Title not found")
        poster_path = details.get("poster_path")
    if not poster_path:
        raise HTTPException(status_code=404, detail="No poster available")

    dest = await client.get_poster(tmdb_id, poster_path, size, media_type)
    if dest is None:
        raise HTTPException(status_code=404, detail="Poster unavailable")

    return FileResponse(str(dest))


@router.get("/backdrop/{tmdb_id}")
async def backdrop(request: Request, tmdb_id: int, size: str = Query("w1280"), media_type: str = Query(None, alias="type")):
    """Serve the cached backdrop for a title; downloads + caches on miss."""
    _ensure_configured(request)
    client = get_tmdb_client(request)
    try:
        # TMDB shares numeric ids across media types; use the caller's type when
        # provided, else the movie-then-tv probe.
        if media_type in ("movie", "tv"):
            details = await client.title_typed(tmdb_id, media_type)
        else:
            details = await client.title(tmdb_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Title not found")
    backdrop_path = details.get("backdrop_path")
    if not backdrop_path:
        raise HTTPException(status_code=404, detail="No backdrop available")
    key = f"{tmdb_id}-bd-{media_type}" if media_type in ("movie", "tv") else f"{tmdb_id}-bd"
    dest = await client.get_image(backdrop_path, key, size)
    if dest is None:
        raise HTTPException(status_code=404, detail="Backdrop unavailable")
    return FileResponse(str(dest))


@router.get("/season/{tmdb_id}/{season}")
async def season(request: Request, tmdb_id: int, season: int):
    """Episodes for a season (still, name, synopsis per episode)."""
    _ensure_configured(request)
    client = get_tmdb_client(request)
    try:
        return await client.season_episodes(tmdb_id, season)
    except Exception:
        raise HTTPException(status_code=404, detail="Season not found")


@router.get("/image")
async def image(request: Request, path: str, key: str, size: str = Query("w300")):
    """Serve a cached TMDB image (e.g. an episode still); downloads on miss."""
    _ensure_configured(request)
    client = get_tmdb_client(request)
    dest = await client.get_image(path, key, size)
    if dest is None:
        raise HTTPException(status_code=404, detail="Image unavailable")
    return FileResponse(str(dest))


# ---------------------------------------------------------------------------
# In-app auth (API token stored in the settings table)
# ---------------------------------------------------------------------------

class KeyRequest(BaseModel):
    key: str


@router.get("/status")
async def status(request: Request) -> dict:
    client = get_tmdb_client(request)
    return {"configured": client.is_configured()}


@router.post("/auth")
async def set_key(payload: KeyRequest, request: Request) -> dict:
    client = get_tmdb_client(request)
    key = payload.key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="key required")
    if not await client.validate(key):
        raise HTTPException(status_code=401, detail="invalid TMDB token")
    client.set_key(key)
    return {"configured": True}


@router.delete("/auth")
async def clear_key(request: Request) -> dict:
    client = get_tmdb_client(request)
    client.clear_key()
    return {"configured": False}
