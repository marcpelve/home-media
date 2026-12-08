"""In-memory cache of scraped sources, strictly per title (v0.3.0 item 2).

Used by routers/sources.py (POST /sources/{tmdb_id}). A scrape takes 10-30 s,
so reopening the same title or episode within TTL_S reuses the result.

Rules (a title is (tmdb_id, type): TMDB reuses ids across movies and shows):
- the key is (tmdb_id, type, season, episode), built from the resolved type;
  movies always use season/episode None. There is no "last opened" slot.
- only non-empty results are stored, without the Torbox `cached` flags (the
  router recomputes those on every response, so their expiry applies).
- one scrape per key at a time: get_or_scrape keeps a shared task per key,
  and callers await it through asyncio.shield, so a request the frontend
  aborts still lets the scrape finish and fill the cache, and a Play that
  arrives mid-prefetch waits on the same scrape instead of starting another.

Memory only (never persisted): sources go stale quickly. Bounded LRU.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Awaitable, Callable

TTL_S = 1800
MAX_ENTRIES = 64

Key = tuple  # (tmdb_id, type, season, episode)


def make_key(tmdb_id: int, media_type: str, season: int | None, episode: int | None) -> Key:
    if media_type != "tv":
        season = episode = None
    return (int(tmdb_id), media_type, season, episode)


def _strip(results: list[dict]) -> list[dict]:
    return [{k: v for k, v in s.items() if k != "cached"} for s in results]


class SourceCache:
    def __init__(self, ttl_s: float = TTL_S, max_entries: int = MAX_ENTRIES,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_s = ttl_s
        self.max_entries = max_entries
        self._clock = clock
        self._entries: OrderedDict[Key, tuple[float, list[dict]]] = OrderedDict()
        self._tasks: dict[Key, asyncio.Task] = {}

    def get(self, key: Key) -> tuple[list[dict], float] | None:
        """(copy of the results, age in seconds), or None if absent/stale."""
        hit = self._entries.get(key)
        if hit is None:
            return None
        stored_at, results = hit
        age = self._clock() - stored_at
        if age >= self.ttl_s:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return [dict(s) for s in results], age

    def put(self, key: Key, results: list[dict]) -> None:
        if not results:
            return
        self._entries[key] = (self._clock(), _strip(results))
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)

    async def _run(self, key: Key, factory: Callable[[], Awaitable[list[dict]]]) -> list[dict]:
        try:
            results = await factory()
            self.put(key, results or [])
            return results or []
        finally:
            self._tasks.pop(key, None)

    async def get_or_scrape(self, key: Key, factory: Callable[[], Awaitable[list[dict]]],
                            refresh: bool = False) -> tuple[list[dict], bool, float]:
        """Return (results, from_cache, age_s). refresh skips the stored
        entry; a scrape already running for the key is joined either way
        (it is as fresh as a new one)."""
        if not refresh:
            hit = self.get(key)
            if hit is not None:
                return hit[0], True, hit[1]
        task = self._tasks.get(key)
        if task is None:
            task = asyncio.ensure_future(self._run(key, factory))
            # Nobody may be left awaiting a failed scrape (every caller
            # aborted): retrieve its exception so asyncio doesn't warn.
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
            self._tasks[key] = task
        results = await asyncio.shield(task)
        return [dict(s) for s in results], False, 0.0
