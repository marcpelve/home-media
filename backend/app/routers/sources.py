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
import contextlib

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app import anime_sources, hdr_lowspec, seasons
from app.coco_driver import (MIN_QUALITY_RANK, _parse_capabilities, _quality_rank,
                             build_movie_data, build_tv_data, rank_sources, scrape)
from app.routers.settings import language_settings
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


async def _anime_numbers(request, client, details, season, episode) -> dict:
    """seasons.episode_numbers with the title's layout (cached TMDB data)."""
    try:
        layout = (await seasons.season_layout(
            client, request.app.state.db_path, details))["layout"]
    except Exception:
        layout = None
    return seasons.episode_numbers(details, layout, season, episode)


async def _anime_titles(client, tmdb_id: int, details: dict) -> list[str]:
    try:
        alts = await client.alternative_titles(tmdb_id)
    except Exception:
        alts = None
    return anime_sources.search_titles(details, alts)


async def _scrape_anime(data: dict, titles: list[str], numbers: dict) -> list[dict]:
    """Cocoscrapers and nyaa together, merged by hash (the better-seeded copy
    wins), 1080p and up, ranked like Cocoscrapers' own results."""
    coco, nyaa = await asyncio.gather(
        asyncio.to_thread(scrape, data),
        anime_sources.search(titles, numbers, _parse_capabilities),
    )
    best: dict[str, dict] = {}
    for src in coco:
        # Cocoscrapers' names get the anime tags nyaa's already have.
        extra = anime_sources.audio_tags(src.get("name", "")) + \
            anime_sources.subtitle_tags(src.get("name", ""))
        src["tags"] = [*(src.get("tags") or []), *(t for t in extra if t not in (src.get("tags") or []))]
    for src in [*nyaa, *coco]:  # nyaa's copy (English category) first on ties
        if _quality_rank(src["quality"]) < MIN_QUALITY_RANK:
            continue
        prev = best.get(src["hash"])
        if prev is None:
            best[src["hash"]] = src
            continue
        # The same torrent from both: the better-seeded copy, with both
        # copies' tags (nyaa's "EN Subs" comes from its category).
        keep, other = (src, prev) if src["seeders"] > prev["seeders"] else (prev, src)
        keep["tags"] = [*keep.get("tags", []),
                        *(t for t in other.get("tags", []) if t not in keep.get("tags", []))]
        best[src["hash"]] = keep
    return rank_sources(list(best.values()))


def _want_dub(db_path: str) -> bool:
    """Anime audio wanted in a dub: the audio language isn't Japanese and
    "prefer original audio" is off (with it on, Japanese plays anyway)."""
    prefs = language_settings(db_path)
    return prefs["audio_lang"] not in ("ja", "jpn") and not prefs["prefer_original_audio"]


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
    # Anime (v0.4.0): nyaa next to Cocoscrapers, and both search by the
    # real season (Blue Box S02E01, not TMDB's S01E26). The cache key above
    # stays TMDB's numbers.
    numbers = None
    if is_episode and seasons.is_anime(details):
        numbers = await _anime_numbers(request, client, details, query.season, query.episode)
    if is_episode:
        year = _extract_year(details.get("first_air_date"))
        show_title = details.get("name", "")
        s, e = numbers["display"] if numbers else (query.season, query.episode)
        data = build_tv_data(
            show_title=show_title,
            year=year,
            imdb=imdb,
            season=s,
            episode=e,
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

    # Downloads stop reading while the scrape runs (review 2026-12-09 §2):
    # with two of them at full speed, every provider timed out.
    mgr = getattr(request.app.state, "downloads", None)

    def paused():
        return mgr.paused_for_lookup() if mgr is not None else contextlib.nullcontext()

    if numbers is not None:
        titles = await _anime_titles(client, tmdb_id, details)

        async def factory():
            with paused():
                return await _scrape_anime(data, titles, numbers)
    else:
        async def factory():
            with paused():
                return await asyncio.to_thread(scrape, data)
    results, from_cache, age_s = await _get_source_cache(request).get_or_scrape(
        key, factory, refresh=query.refresh)
    # Ranked per response, not in the cache, so a change to the Language or
    # HDR settings (or moving the app to another screen) applies at once.
    db_path = request.app.state.db_path
    dv_last = await asyncio.to_thread(
        hdr_lowspec.dv_only_last, db_path, getattr(request.app.state, "hdr", None))
    if numbers is not None or dv_last:
        results = rank_sources(results, numbers is not None and _want_dub(db_path), dv_last)
    # Annotate each source with whether it is already cached on the Torbox
    # debrid (cached = instant download): one request for the new hashes;
    # known ones short-circuit through the debrid_state cache. Recomputed on
    # cache hits too, so a "not cached" answer's expiry
    # (torbox.NOT_CACHED_TTL_H) applies.
    torbox = request.app.state.torbox_client
    flags = await torbox.check_cached_many([s["hash"] for s in results])
    for s in results:
        s["cached"] = bool(flags.get(s["hash"]))
    return {
        "sources": results,
        "count": len(results),
        "key": {"tmdb_id": key[0], "type": key[1], "season": key[2], "episode": key[3]},
        "from_cache": from_cache,
        "age_s": round(age_s),
    }
