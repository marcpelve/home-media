"""Home's recommendation rows, from TMDB and the local watch history (v0.4.3).

They replace Trakt's recommendations, which only knew the history from
before sync moved to Drive. Used by GET /tmdb/recommendations:

- "Recommended for You": TMDB's recommendations for the last
  FOR_YOU_SEEDS titles watched, merged; a title several of them recommend
  ranks first.
- "Because You Watched <title>": one per tab (CATS), from the title last
  watched in that tab: the last movie for Movies, the last show for TV, the
  last anime for Anime (and its Shows / Movies), the last of anything for
  All. Its picks are kept to the tab, minus what "Recommended for You"
  shows there (unless that leaves fewer than BECAUSE_MIN_ITEMS). A single
  row from the very last title left the other tabs empty: an anime watched
  last gave Movies and TV no row at all (round 1 testing, 2026-12-19).

Both leave out anything with watch progress here or removed from Continue
Watching. One title's lookup failing only drops its picks.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3

from app import seasons
from app.library import _cached_details
from app.routers.library import _watched_at

log = logging.getLogger(__name__)

FOR_YOU_SEEDS = 10
FOR_YOU_MAX = 20
BECAUSE_MAX = 20
# Below this, "Because You Watched" may repeat "Recommended for You" picks
# rather than show an almost empty row.
BECAUSE_MIN_ITEMS = 4
# The tabs a "Because You Watched" row is made for, as the frontend names
# them: CAT_TABS, and "anime:<sub>" for the Anime tab's Shows / Movies.
CATS = ("all", "movie", "tv", "anime", "anime:tv", "anime:movie")


def seeds(db_path: str, limit: int | None = FOR_YOU_SEEDS) -> list[dict]:
    """The titles most recently watched, newest first, one per (id, type):
    [{"id", "type", "title"}]. "Watched" is as Continue Watching has it:
    completed_at for a finished row, else updated_at. A row with neither
    progress nor completion (an unmarked episode) isn't watching.
    limit=None: every title watched."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT title_id, type, completed, completed_at, updated_at "
            "FROM watch_progress WHERE completed = 1 OR position_ms > 0"
        ).fetchall()
        names = {
            (r[0], r[1]): r[2]
            for r in conn.execute("SELECT tmdb_id, type, title FROM titles").fetchall()
        }
    finally:
        conn.close()
    latest: dict[tuple[int, str], str] = {}
    for r in rows:
        if r["type"] not in ("movie", "tv"):
            continue
        key = (r["title_id"], r["type"])
        at = _watched_at(r)
        if at > latest.get(key, ""):
            latest[key] = at
    ordered = sorted(latest.items(), key=lambda kv: kv[1], reverse=True)[:limit]
    return [{"id": tid, "type": typ, "title": names.get((tid, typ)) or ""}
            for (tid, typ), _ in ordered]


def excluded(db_path: str) -> set[tuple[int, str]]:
    """(id, type) of every title with any watch progress here, or removed
    from Continue Watching: not worth recommending."""
    conn = sqlite3.connect(db_path)
    try:
        out = {(r[0], r[1]) for r in conn.execute(
            "SELECT DISTINCT title_id, type FROM watch_progress").fetchall()}
        out |= {(r[0], r[1]) for r in conn.execute(
            "SELECT title_id, type FROM continue_hidden").fetchall()}
    finally:
        conn.close()
    return out


def _key(it: dict) -> tuple[int, str]:
    return (it["id"], it.get("media_type") or "")


def merge_for_you(lists: list[list[dict]], skip: set[tuple[int, str]],
                  limit: int = FOR_YOU_MAX) -> list[dict]:
    """One list from several seeds' recommendation lists: the titles most
    seeds recommend first, then the better average position, then TMDB's
    popularity."""
    score: dict[tuple[int, str], dict] = {}
    for recs in lists:
        seen_here: set[tuple[int, str]] = set()
        for rank, it in enumerate(recs):
            k = _key(it)
            if k in skip or k in seen_here:
                continue
            seen_here.add(k)
            s = score.setdefault(k, {"item": it, "n": 0, "ranks": 0})
            s["n"] += 1
            s["ranks"] += rank
    ordered = sorted(
        score.values(),
        key=lambda s: (-s["n"], s["ranks"] / s["n"], -(s["item"].get("popularity") or 0)),
    )
    return [s["item"] for s in ordered[:limit]]


def because_items(recs: list[dict], skip: set[tuple[int, str]],
                  shown: list[dict], limit: int = BECAUSE_MAX) -> list[dict]:
    """One seed's picks, minus `skip` and what `shown` already has, unless
    that leaves fewer than BECAUSE_MIN_ITEMS: then the repeats stay."""
    fresh = [it for it in recs if _key(it) not in skip]
    shown_keys = {_key(it) for it in shown}
    unique = [it for it in fresh if _key(it) not in shown_keys]
    return (unique if len(unique) >= BECAUSE_MIN_ITEMS else fresh)[:limit]


def rec_is_anime(it: dict) -> bool:
    """seasons.is_anime for a TMDB list result (genre_ids, not genres), as
    the frontend's tmdbIsAnime tags it."""
    genres = it.get("genre_ids") or [g.get("id") for g in it.get("genres") or []
                                     if isinstance(g, dict)]
    return seasons.ANIMATION in genres and (
        it.get("original_language") == "ja" or "JP" in (it.get("origin_country") or []))


def cats_of(media_type: str, anime: bool) -> set[str]:
    """The tabs a title shows under (the frontend's filterByCat)."""
    if anime:
        return {"all", "anime", f"anime:{media_type}"}
    return {"all", media_type}


def in_cat(it: dict, cat: str) -> bool:
    return cat in cats_of(it.get("media_type") or "", rec_is_anime(it))


async def _seed_is_anime(conn, client, seed: dict) -> bool:
    """From the cached details (Continue Watching keeps them for what's
    watched); a title with none is looked up once (cached afterwards).
    Fills in a missing title name on the way."""
    details = _cached_details(conn, seed["id"], seed["type"])
    if details is None:
        try:
            details = await client.title_typed(seed["id"], seed["type"], need_imdb=False)
        except Exception as e:
            log.warning("recommendations: no details for %s %s: %s",
                        seed["type"], seed["id"], type(e).__name__)
            return False
    if not seed["title"]:
        seed["title"] = details.get("title") or details.get("name") or ""
    return seasons.is_anime(details)


async def build(db_path: str, client) -> dict:
    """{"for_you": [...], "because": {cat: {"seed": {...}, "items": [...]}}}
    with a key for each tab in CATS that has a row.

    With a single title watched, "Recommended for You" would just repeat
    "Because You Watched", so it's left empty until there are two."""
    history = seeds(db_path, limit=None)
    if not history:
        return {"for_you": [], "because": {}}
    skip = excluded(db_path)
    top = history[:FOR_YOU_SEEDS]

    # Each tab's seed: the newest title that shows under it. Walk the
    # history until every tab has one (usually within the first few).
    seed_for: dict[str, dict] = {}
    conn = sqlite3.connect(db_path)
    try:
        for seed in history:
            if len(seed_for) == len(CATS):
                break
            for cat in cats_of(seed["type"], await _seed_is_anime(conn, client, seed)):
                seed_for.setdefault(cat, seed)
    finally:
        conn.close()

    async def recs_for(seed: dict) -> list[dict]:
        try:
            return await client.recommendations(seed["id"], seed["type"])
        except Exception as e:  # one title failing only drops its picks
            log.warning("recommendations for %s %s failed: %s",
                        seed["type"], seed["id"], type(e).__name__)
            return []

    # One lookup per title: the tab seeds are mostly among the top ones.
    wanted: dict[tuple[int, str], dict] = {}
    for seed in [*top, *seed_for.values()]:
        wanted.setdefault((seed["id"], seed["type"]), seed)
    keys = list(wanted)
    fetched = await asyncio.gather(*[recs_for(wanted[k]) for k in keys])
    lists = dict(zip(keys, fetched))

    for_you = (merge_for_you([lists[(s["id"], s["type"])] for s in top], skip)
               if len(top) > 1 else [])

    because: dict[str, dict] = {}
    for cat in CATS:
        seed = seed_for.get(cat)
        if seed is None:
            continue
        picks = [it for it in lists[(seed["id"], seed["type"])] if in_cat(it, cat)]
        shown = [it for it in for_you if in_cat(it, cat)]
        items = because_items(picks, skip, shown)
        if items:
            because[cat] = {"seed": {"id": seed["id"], "type": seed["type"],
                                     "title": seed["title"]},
                            "items": items}
    return {"for_you": for_you, "because": because}
