"""Home's recommendation rows, from TMDB and the local watch history (v0.4.3).

They replace Trakt's recommendations, which only knew the history from
before sync moved to Drive. Used by GET /tmdb/recommendations:

Both are made per tab (CATS), from what was watched in that tab. One list
filtered by tab left tabs almost empty: with 7 shows, 2 movies and 1 anime
watched last, 18 of 20 "Recommended for You" picks were shows (review
2026-12-19).

- "Recommended for You": TMDB's recommendations for the last
  FOR_YOU_SEEDS titles watched in the tab, merged and kept to the tab; a
  title several of them recommend ranks first.
- "Because You Watched <title>": one per tab, from the title last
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
# Home waits for these rows, so TMDB is asked for several titles at once.
LOOKUPS_AT_ONCE = 8
# Watched titles with no cached details, looked up per request to learn
# whether they're anime. Only a big import has more; the next requests get
# the rest, since every answer is cached.
MAX_DETAIL_LOOKUPS = 40
# The tabs the rows are made for, as the frontend names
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


def _cached_anime(db_path: str, history: list[dict]) -> list[bool | None]:
    """For each watched title, whether it's anime, from its cached details
    (Continue Watching keeps them for what's watched); None when there are
    none. Fills in missing title names on the way."""
    conn = sqlite3.connect(db_path)
    try:
        out: list[bool | None] = []
        for seed in history:
            details = _cached_details(conn, seed["id"], seed["type"])
            out.append(None if details is None else _note_details(seed, details))
        return out
    finally:
        conn.close()


def _note_details(seed: dict, details: dict) -> bool:
    if not seed["title"]:
        seed["title"] = details.get("title") or details.get("name") or ""
    return seasons.is_anime(details)


async def build(db_path: str, client) -> dict:
    """{"for_you": {cat: [...]},
        "because": {cat: {"seed": {...}, "items": [...]}}}
    with a key for each tab in CATS that has that row.

    With a single title watched in a tab, "Recommended for You" would just
    repeat "Because You Watched", so it's left out until there are two."""
    history = seeds(db_path, limit=None)
    if not history:
        return {"for_you": {}, "because": {}}
    skip = excluded(db_path)
    limit = asyncio.Semaphore(LOOKUPS_AT_ONCE)

    # In a thread: it parses every watched title's details.
    anime = await asyncio.to_thread(_cached_anime, db_path, history)

    async def look_up(i: int) -> None:
        seed = history[i]
        try:
            async with limit:
                details = await client.title_typed(seed["id"], seed["type"], need_imdb=False)
            anime[i] = _note_details(seed, details)
        except Exception as e:
            log.warning("recommendations: no details for %s %s: %s",
                        seed["type"], seed["id"], type(e).__name__)
            anime[i] = False

    unknown = [i for i, a in enumerate(anime) if a is None]
    await asyncio.gather(*[look_up(i) for i in unknown[:MAX_DETAIL_LOOKUPS]])

    # Each tab's titles, newest first.
    tab_seeds: dict[str, list[dict]] = {}
    for seed, is_anime in zip(history, anime):
        if is_anime is None:
            continue  # not looked up yet
        for cat in cats_of(seed["type"], is_anime):
            in_tab = tab_seeds.setdefault(cat, [])
            if len(in_tab) < FOR_YOU_SEEDS:
                in_tab.append(seed)

    async def recs_for(seed: dict) -> list[dict]:
        try:
            async with limit:
                return await client.recommendations(seed["id"], seed["type"])
        except Exception as e:  # one title failing only drops its picks
            log.warning("recommendations for %s %s failed: %s",
                        seed["type"], seed["id"], type(e).__name__)
            return []

    # One lookup per title: the tabs share most of theirs.
    wanted: dict[tuple[int, str], dict] = {}
    for in_tab in tab_seeds.values():
        for seed in in_tab:
            wanted.setdefault((seed["id"], seed["type"]), seed)
    fetched = await asyncio.gather(*[recs_for(seed) for seed in wanted.values()])
    lists = dict(zip(wanted, fetched))

    for_you: dict[str, list[dict]] = {}
    because: dict[str, dict] = {}
    for cat in CATS:
        in_tab = tab_seeds.get(cat)
        if not in_tab:
            continue
        # Kept to the tab before the merge, so its cap counts the tab's own.
        picks = [[it for it in lists[(s["id"], s["type"])] if in_cat(it, cat)] for s in in_tab]
        shown = merge_for_you(picks, skip) if len(in_tab) > 1 else []
        if shown:
            for_you[cat] = shown
        seed = in_tab[0]
        items = because_items(picks[0], skip, shown)
        if items:
            because[cat] = {"seed": {"id": seed["id"], "type": seed["type"],
                                     "title": seed["title"]},
                            "items": items}
    return {"for_you": for_you, "because": because}
