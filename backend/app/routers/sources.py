"""Source-finding endpoints (Cocoscrapers).

Mounted at /sources in main.py. POST /sources/{tmdb_id} returns a ranked
list of torrent sources for the given title. For TV, pass season/episode
in the request body.

Scrapes are cached for 30 minutes per (tmdb_id, type, season, episode)
(app/source_cache.py); `refresh: true` re-scrapes. The response echoes its
`key` so the frontend can check it before filling a list, plus
`from_cache` and `age_s`.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.coco_driver import build_movie_data, build_tv_data, scrape
from app.source_cache import SourceCache, make_key
from app.tmdb import TmdbClient

router = APIRouter(prefix="/sources", tags=["sources"])


class SourceQuery(BaseModel):
    season: int | None = None
    episode: int | None = None
    media_type: str | None = None  # "movie" | "tv" - disambiguates shared TMDB ids
    refresh: bool = False  # skip (and replace) the cached scrape


def _get_tmdb_client(request: Request) -> TmdbClient:
    return request.app.state.tmdb_client


def _get_source_cache(request: Request) -> SourceCache:
    cache = getattr(request.app.state, "source_cache", None)
    if cache is None:
        cache = request.app.state.source_cache = SourceCache()
    return cache


def _extract_year(date_str: str | None) -> str:
    if date_str and len(date_str) >= 4:
        return date_str[:4]
    return ""


def _extract_aliases(details: dict) -> list[str]:
    raw = details.get("aliases") or []
    if raw and isinstance(raw[0], dict):
        return [a.get("title", "") for a in raw if a.get("title")]
    return raw


@router.post("/{tmdb_id}")
async def get_sources(tmdb_id: int, query: SourceQuery, request: Request):
    client = _get_tmdb_client(request)
    try:
        # TMDB shares numeric ids across movie/tv, so a tv show's id can
        # collide with a movie. When the client tells us the type, fetch it
        # directly (title_typed) to avoid the movie-first fallback returning
        # the wrong title (which lacks an imdb_id and 400s below).
        if query.media_type in ("movie", "tv"):
            details = await client.title_typed(tmdb_id, query.media_type)
        else:
            details = await client.title(tmdb_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Title not found")

    imdb = details.get("imdb_id") or (details.get("external_ids") or {}).get("imdb_id", "")
    if not imdb:
        raise HTTPException(status_code=400, detail="No IMDb ID for this title")

    aliases = _extract_aliases(details)
    # _type is what the TMDB client resolved (title/title_typed); TMDB's own
    # detail payloads carry no media_type.
    media_type = details.get("_type") or details.get("media_type") or (
        "tv" if details.get("first_air_date") else "movie"
    )

    is_episode = media_type == "tv" and query.season is not None and query.episode is not None
    # Built from the resolved type, never the id alone. A show without an
    # episode is scraped like a movie (below) and keyed without one.
    key = make_key(tmdb_id, media_type,
                   query.season if is_episode else None,
                   query.episode if is_episode else None)
    if is_episode:
        year = _extract_year(details.get("first_air_date"))
        show_title = details.get("name", "")
        data = build_tv_data(
            show_title=show_title,
            year=year,
            imdb=imdb,
            season=query.season,
            episode=query.episode,
            aliases=aliases,
        )
    else:
        year = _extract_year(details.get("release_date"))
        title = details.get("title", details.get("name", ""))
        data = build_movie_data(
            title=title,
            year=year,
            imdb=imdb,
            aliases=aliases,
        )

    results, from_cache, age_s = await _get_source_cache(request).get_or_scrape(
        key, lambda: asyncio.to_thread(scrape, data), refresh=query.refresh)
    # Annotate each source with whether it is already cached on the Torbox
    # debrid (cached = instant download). Checks run concurrently, so the
    # wall time is ~one API call; repeated hashes short-circuit through the
    # debrid_state cache. Recomputed on cache hits too, so a "not cached"
    # answer's expiry (torbox.NOT_CACHED_TTL_H) applies.
    torbox = request.app.state.torbox_client
    cached_flags = await asyncio.gather(
        *(torbox.check_cached(s["hash"]) for s in results)
    )
    for s, c in zip(results, cached_flags):
        s["cached"] = bool(c)
    return {
        "sources": results,
        "count": len(results),
        "key": {"tmdb_id": key[0], "type": key[1], "season": key[2], "episode": key[3]},
        "from_cache": from_cache,
        "age_s": round(age_s),
    }
