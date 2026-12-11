"""Home's recommendation rows, from TMDB and the local watch history (v0.4.3).

They replace Trakt's recommendations, which only knew the history from
before sync moved to Drive. Used by GET /tmdb/recommendations:

- "Recommended for You": TMDB's recommendations for the last
  FOR_YOU_SEEDS titles watched, merged; a title several of them recommend
  ranks first.
- "Because You Watched <title>": TMDB's recommendations for the most
  recently watched title, minus what "Recommended for You" already shows
  (unless that leaves fewer than BECAUSE_MIN_ITEMS).

Both leave out anything with watch progress here or removed from Continue
Watching. One title's lookup failing only drops its picks.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3

from app.routers.library import _watched_at

log = logging.getLogger(__name__)

FOR_YOU_SEEDS = 10
FOR_YOU_MAX = 20
BECAUSE_MAX = 20
# Below this, "Because You Watched" may repeat "Recommended for You" picks
# rather than show an almost empty row.
BECAUSE_MIN_ITEMS = 4


def seeds(db_path: str, limit: int = FOR_YOU_SEEDS) -> list[dict]:
    """The titles most recently watched, newest first, one per (id, type):
    [{"id", "type", "title"}]. "Watched" is as Continue Watching has it:
    completed_at for a finished row, else updated_at. A row with neither
    progress nor completion (an unmarked episode) isn't watching."""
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


async def build(db_path: str, client) -> dict:
    """{"for_you": [...], "because": {"seed": {...}, "items": [...]} | None}.

    With a single title watched, "Recommended for You" would just repeat
    "Because You Watched", so it's left empty until there are two."""
    picked = seeds(db_path)
    if not picked:
        return {"for_you": [], "because": None}
    skip = excluded(db_path)

    async def recs_for(seed: dict) -> list[dict]:
        try:
            return await client.recommendations(seed["id"], seed["type"])
        except Exception as e:  # one title failing only drops its picks
            log.warning("recommendations for %s %s failed: %s",
                        seed["type"], seed["id"], type(e).__name__)
            return []

    lists = await asyncio.gather(*[recs_for(s) for s in picked])
    for_you = merge_for_you(lists, skip) if len(picked) > 1 else []

    latest = dict(picked[0])
    if not latest["title"]:
        try:
            details = await client.title_typed(latest["id"], latest["type"], need_imdb=False)
            latest["title"] = details.get("title") or details.get("name") or ""
        except Exception:
            pass
    items = because_items(lists[0], skip, for_you)
    return {"for_you": for_you,
            "because": {"seed": latest, "items": items} if items else None}
