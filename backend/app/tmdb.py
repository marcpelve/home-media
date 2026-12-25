"""TMDB v3 API client with SQLite-backed cache and in-flight de-duplication.

Used by the /tmdb/* router. All calls are cached at day-level TTLs to be
gentle on TMDB's rate limits. The Bearer token comes from Config and is
never logged. Home's requests don't wait for expired answers
(saved_answers_first).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import re
import time
import urllib.parse
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

import httpx
import sqlite3

from app import tls

log = logging.getLogger("app.tmdb")

# TTL choices (seconds):
#   home/trending  1 day  – changes daily at most
#   genres         30 days – effectively static
#   title details  7 days – rare edits (new seasons, cast changes)
#   airing shows   12 h   – see TTL_AIRING
#   reviews        1 day  – new reviews appear daily
#   posters        6 months – image paths are immutable per TMDB
TTL_HOME = 86_400
# The Anime tab's "Airing this week" (v0.4.2): episodes air daily.
TTL_ANIME_AIRING = 6 * 3600
ANIME_TOP_MIN_VOTES = 300
TTL_GENRES = 30 * 86_400
# A title's TMDB recommendations ("people who liked this also liked"):
# they shift slowly, and Home asks for up to 10 titles' worth each load.
TTL_RECOMMENDATIONS = 86_400
TTL_DETAILS = 7 * 86_400
TTL_REVIEWS = 86_400
TTL_POSTER = 180 * 86_400
# A show that is still airing changes on a schedule: a new episode appears,
# next_episode_to_air moves on, a "TBA" air date gets filled in. With the
# 7-day TTL, up-next and the episode cards' "Airs ..." labels could lag a new
# episode by a week. 12 h means a refresh at most twice a day per show, which
# is still gentle on TMDB's rate limits. Ended shows and finished seasons
# keep TTL_DETAILS.
TTL_AIRING = 12 * 3600
# A season whose newest episode aired this recently can still get edits
# (titles, overviews, stills, corrected dates), so it stays on TTL_AIRING.
AIRING_RECENT_DAYS = 14
# TMDB unreachable: for this long, whatever is saved is used straight away
# instead of waiting for each request to time out.
OFFLINE_RETRY_S = 60.0
# Home (saved_answers_first): how long after it expired an answer may still be
# shown while the new one is fetched. prune_cache keeps the lists as long.
SAVED_OK_S = 7 * 86_400
# Those fetches start after this, so Home's own requests and drawing go
# first on a slow PC, and run a few at a time (as CW_CONCURRENCY).
REFRESH_AFTER_S = 0.5
REFRESH_AT_ONCE = 4
AIRING_STATUSES = frozenset({"Returning Series", "In Production", "Planned", "Pilot"})


def _parse_date(value) -> date | None:
    """TMDB date string (YYYY-MM-DD) -> date; None for null/empty/garbage."""
    if not value or not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def airing_ttl(details: dict) -> int:
    """TTL for a tv details payload: TTL_AIRING while the show is airing."""
    if details.get("next_episode_to_air"):
        return TTL_AIRING
    if details.get("status") in AIRING_STATUSES:
        return TTL_AIRING
    return TTL_DETAILS


def season_ttl(season: dict, today: date | None = None) -> int:
    """TTL for a tv season payload: TTL_AIRING while any episode is unaired,
    undated, or aired within the last AIRING_RECENT_DAYS days."""
    episodes = season.get("episodes") or []
    if not episodes:
        # A season TMDB lists before its episodes exist is about to air.
        return TTL_AIRING
    today = today or date.today()
    recent = today - timedelta(days=AIRING_RECENT_DAYS)
    for ep in episodes:
        aired = _parse_date(ep.get("air_date"))
        if aired is None or aired >= recent:
            return TTL_AIRING
    return TTL_DETAILS


class SavedAnswers:
    """The saved answers one request used, each with the fetch of its new one."""

    def __init__(self) -> None:
        self.refreshes: set[asyncio.Task] = set()

    @property
    def done(self) -> bool:
        return all(t.done() for t in self.refreshes)

    @property
    def changed(self) -> int:
        """How many new answers differ from the saved ones, so far."""
        return sum(t.done() and not t.cancelled() and t.result() for t in self.refreshes)


_saved_first: contextvars.ContextVar[SavedAnswers | None] = contextvars.ContextVar(
    "saved_first", default=None)


@contextlib.contextmanager
def saved_answers_first():
    """For Home's requests: inside this, an expired answer (SAVED_OK_S) is
    used at once and the new one is fetched behind it, so the first opening
    of the day doesn't wait for TMDB. Everything else waits for the new one:
    a title's page must know today's episodes."""
    saved = SavedAnswers()
    token = _saved_first.set(saved)
    try:
        yield saved
    finally:
        _saved_first.reset(token)


# These move every day, and nothing on Home shows them.
_NOT_SHOWN = {"popularity", "vote_average", "vote_count"}


def _shown(value):
    """A payload without _NOT_SHOWN, to tell whether anything really changed."""
    if isinstance(value, dict):
        return {k: _shown(v) for k, v in value.items() if k not in _NOT_SHOWN}
    if isinstance(value, list):
        return [_shown(v) for v in value]
    return value


_DATE = re.compile(r"\d{4}-\d\d-\d\d")

# What a damaged database or row raises (_cache_failed).
_CACHE_ERRORS = (sqlite3.Error, ValueError, TypeError)

POSTER_SIZES = ["w92", "w154", "w185", "w342", "w500", "w780", "original"]


class TmdbNotConfigured(httpx.HTTPError):
    """No TMDB key. An HTTPError, so callers treat it like being offline."""


class TmdbClient:
    """Async TMDB client with cache + per-path lock de-duplication."""

    def __init__(
        self,
        token: str,
        db_path: str | Path,
        poster_dir: str | Path | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = token
        self._db_path = str(db_path)
        self._poster_dir = Path(poster_dir) if poster_dir else None
        self._client = client
        self._owns_client = client is None
        self._locks: dict[str, asyncio.Lock] = {}
        self._offline_until = 0.0  # time.monotonic()
        self._cache_warned_at: float | None = None  # time.monotonic()
        self._refreshing: dict[str, asyncio.Task] = {}  # cache key -> fetch behind Home
        self._refresh_gate = asyncio.Semaphore(REFRESH_AT_ONCE)
        self._refresh_paused_until = 0.0  # time.monotonic()
        self._refresh_started = 0.0  # time.monotonic()
        self._refresh_errors: list[str] = []
        self._refresh_count = self._refresh_changed = 0
        self._gone: set[str] = set()  # cache keys TMDB answered 404 for
        # Requests that went to TMDB (cache misses) while someone waited, for
        # timing log lines.
        self.network_fetches = 0

    async def __aenter__(self) -> "TmdbClient":
        if self._client is None:
            self._client = httpx.AsyncClient(
                verify=tls.context(),
                base_url="https://api.themoviedb.org/3",
                headers={"Authorization": f"Bearer {self._token}"},
                params={"language": "en-US"},
                timeout=15.0,
            )
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
        refreshes = list(self._refreshing.values())
        for task in refreshes:
            task.cancel()
        await asyncio.gather(*refreshes, return_exceptions=True)
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    # -- API key (in-app auth) ------------------------------------------------

    def _set_setting(self, key: str, value: str) -> None:
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            conn.commit()
        finally:
            conn.close()

    def _get_setting(self, key: str) -> str | None:
        conn = sqlite3.connect(self._db_path)
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            return row[0] if row else None
        finally:
            conn.close()

    def set_key(self, key: str) -> None:
        """Store the API token in the settings table (in-app auth)."""
        self._set_setting("tmdb_api_key", key.strip())
        # Ask again now, not in a minute.
        self._offline_until = self._refresh_paused_until = 0.0

    def get_key(self) -> str | None:
        """The API token stored in the settings table, if any."""
        return self._get_setting("tmdb_api_key")

    def clear_key(self) -> None:
        """Remove the stored API token."""
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute("DELETE FROM settings WHERE key = 'tmdb_api_key'")
            conn.commit()
        finally:
            conn.close()

    def _effective_key(self) -> str:
        """Token used for requests: the settings-table key wins over the
        .env-supplied token, so a key saved in-app takes effect immediately."""
        return self.get_key() or self._token

    def is_configured(self) -> bool:
        return bool(self._effective_key())

    async def validate(self, key: str) -> bool:
        """Check that an API token is accepted by TMDB (GET /configuration)."""
        key = (key or "").strip()
        if not key:
            return False
        created = self._client is None
        if created:
            await self.__aenter__()
        client = self._client
        assert client is not None
        try:
            resp = await client.get(
                "/configuration",
                headers={"Authorization": f"Bearer {key}"},
            )
            return resp.status_code == 200
        finally:
            if created:
                await client.aclose()

    # -- cache helpers -------------------------------------------------------
    # The cache is only a copy of TMDB's answers, but most of the database
    # file, so damage to the file most likely hits it. An error in it is
    # logged and counts as "nothing saved": it must not stop the app or a page.

    def _cache_failed(self, what: str, e: Exception) -> None:
        # Home alone reads it a hundred times: one line a minute will do.
        now = time.monotonic()
        if self._cache_warned_at is None or now - self._cache_warned_at >= 60:
            self._cache_warned_at = now
            log.warning("tmdb cache: couldn't %s, going on without it: %s: %s",
                        what, type(e).__name__, e)

    def _cache_get(
        self,
        path: str,
        ttl: int,
        ttl_for: Callable[[dict], int] | None = None,
    ) -> dict | None:
        """Return cached payload if fresh, else None.

        Freshness uses the ttl stored with the row. With ttl_for, the payload's
        own ttl is applied too (the smaller wins), so rows cached under a
        longer TTL before ttl_for existed shorten straight away - no
        migration needed.
        """
        try:
            with contextlib.closing(sqlite3.connect(self._db_path)) as conn:
                row = conn.execute(
                    "SELECT payload, created_at, ttl_seconds FROM tmdb_cache WHERE path = ?",
                    (path,),
                ).fetchone()
            if row is None:
                return None
            payload, created_at, stored_ttl = row
            age = time.time() - created_at
            if age > stored_ttl:
                return None
            data = json.loads(payload)
            if ttl_for is not None and age > ttl_for(data):
                return None
            return data
        except _CACHE_ERRORS as e:
            self._cache_failed("read", e)
            return None

    def _cache_any_age(self, path: str) -> dict | None:
        """The saved payload, expired or not."""
        try:
            with contextlib.closing(sqlite3.connect(self._db_path)) as conn:
                row = conn.execute("SELECT payload FROM tmdb_cache WHERE path = ?",
                                   (path,)).fetchone()
            return json.loads(row[0]) if row else None
        except _CACHE_ERRORS as e:
            self._cache_failed("read", e)
            return None

    def _cache_recent(self, path: str) -> tuple[dict, str] | None:
        """The saved payload, parsed and as text, if it expired at most
        SAVED_OK_S ago. The lists of what's new have today's date in their
        path: an earlier day's does for those."""
        try:
            with contextlib.closing(sqlite3.connect(self._db_path)) as conn:
                row = conn.execute(
                    "SELECT payload FROM tmdb_cache WHERE path GLOB ? "
                    "AND created_at + ttl_seconds > ? ORDER BY created_at DESC LIMIT 1",
                    (_DATE.sub("????-??-??", path), time.time() - SAVED_OK_S)).fetchone()
            return (json.loads(row[0]), row[0]) if row else None
        except _CACHE_ERRORS as e:
            self._cache_failed("read", e)
            return None

    def prune_cache(self) -> int:
        """Delete saved answers nothing reads again; returns how many.

        Searches and the dated lists (their date is in the key) a week after
        they expire, the rest after 90 days. Titles' own details are kept:
        the offline library and the Anime tab use them at any age."""
        now = time.time()
        try:
            with contextlib.closing(sqlite3.connect(self._db_path)) as conn:
                n = conn.execute(
                    "DELETE FROM tmdb_cache WHERE NOT (path GLOB 'tv/[0-9]*' AND path NOT GLOB 'tv/*/*') "
                    "AND NOT (path GLOB 'movie/[0-9]*' AND path NOT GLOB 'movie/*/*') "
                    "AND created_at + ttl_seconds < CASE WHEN path LIKE '%?%' THEN ? ELSE ? END",
                    (now - 7 * 86_400, now - 90 * 86_400)).rowcount
                conn.commit()
            return n
        except _CACHE_ERRORS as e:
            self._cache_failed("clean up", e)
            return 0

    def _cache_set(self, path: str, payload: dict, ttl: int) -> None:
        try:
            with contextlib.closing(sqlite3.connect(self._db_path)) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO tmdb_cache (path, payload, created_at, ttl_seconds) "
                    "VALUES (?, ?, ?, ?)",
                    (path, json.dumps(payload), time.time(), ttl),
                )
                conn.commit()
        except _CACHE_ERRORS as e:
            self._cache_failed("save to", e)

    # -- new answers behind Home (saved_answers_first) -----------------------

    def _refresh_later(self, key: str, *args) -> asyncio.Task:
        """The running fetch of this answer, or a new one."""
        task = self._refreshing.get(key)
        if task is None:
            if not self._refreshing:
                self._refresh_started = time.monotonic()
                self._refresh_count = self._refresh_changed = 0
                self._refresh_errors = []
            self._refresh_count += 1
            task = self._refreshing[key] = asyncio.create_task(self._refresh(key, *args))
            task.add_done_callback(lambda t: self._refresh_ended(key, t))
        return task

    async def _refresh(self, key: str, old: str, path: str, ttl: int, params: dict | None,
                       ttl_for: Callable[[dict], int] | None) -> bool:
        """Fetch and save the new answer; True when it differs from the old
        one in something Home can show. Never raises: Home has its answer."""
        await asyncio.sleep(REFRESH_AFTER_S)
        async with self._refresh_gate:
            if self._refresh_paused():
                self._refresh_errors.append("not asked")
                return False
            try:
                new = await self._fetch(path, ttl, params, ttl_for, behind=True)
                return _shown(json.loads(old)) != _shown(new)
            except Exception as e:
                status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else 0
                if status == 404:
                    # Gone from TMDB: Home drops it, as without a saved answer.
                    self._gone.add(key)
                    return True
                self._refresh_errors.append(f"HTTP {status}" if status else type(e).__name__)
                if status < 500:
                    # No connection, a refused key or too many requests: the
                    # others would only fail too.
                    self._refresh_paused_until = time.monotonic() + OFFLINE_RETRY_S
                return False

    def _refresh_paused(self) -> bool:
        return time.monotonic() < max(self._offline_until, self._refresh_paused_until)

    def _refresh_ended(self, key: str, task: asyncio.Task) -> None:
        self._refreshing.pop(key, None)
        if task.cancelled():
            return  # closing
        self._refresh_changed += task.result()
        if self._refreshing:
            return
        failed = len(self._refresh_errors)
        log.log(logging.WARNING if failed else logging.INFO,
                "home: refreshed %d of %d saved answers, %d changed, %d ms%s",
                self._refresh_count - failed, self._refresh_count, self._refresh_changed,
                (time.monotonic() - self._refresh_started) * 1000,
                f" (first error: {self._refresh_errors[0]})" if failed else "")

    # -- core fetch ----------------------------------------------------------

    async def _fetch(
        self,
        path: str,
        ttl: int,
        params: dict | None = None,
        ttl_for: Callable[[dict], int] | None = None,
        behind: bool = False,
    ) -> dict:
        """Fetch a TMDB path with cache + de-duplication.

        When TMDB can't be reached (no connection, a timeout, a 5xx or 429),
        an expired answer is used rather than failing: without it, every
        show still airing dropped out of Continue Watching 12 hours after
        the PC went offline.

        ttl_for, if given, picks the TTL from the payload itself (stored on
        write, applied on read alongside the stored one); ttl is the default.

        Inside saved_answers_first() an expired answer is used straight away.
        behind=True is the fetch that follows it (_refresh, which also logs
        for it): only a new answer will do, so a failure is raised.
        """
        # Cache key must include params: same path with different query
        # strings (e.g. search) must not collide, else the first result wins.
        cache_key = path if not params else f"{path}?{urllib.parse.urlencode(sorted(params.items()))}"
        # Check cache first
        cached = self._cache_get(cache_key, ttl, ttl_for)
        if cached is not None:
            return cached

        saved = None if behind else _saved_first.get()
        if saved is not None and cache_key not in self._gone:
            old = self._cache_recent(cache_key)
            if old is not None:
                if self.is_configured() and not self._refresh_paused():
                    saved.refreshes.add(self._refresh_later(
                        cache_key, old[1], path, ttl, params, ttl_for))
                return old[0]

        # De-duplicate in-flight requests per cache key
        if cache_key not in self._locks:
            self._locks[cache_key] = asyncio.Lock()
        lock = self._locks[cache_key]

        async with lock:
            # Re-check cache after acquiring lock (another coroutine may have
            # populated it while we waited).
            cached = self._cache_get(cache_key, ttl, ttl_for)
            if cached is not None:
                return cached

            if time.monotonic() < self._offline_until and not behind:
                old = self._cache_any_age(cache_key)
                if old is not None:
                    return old

            if not self.is_configured():
                # A new PC before the key is entered (Drive can already have
                # filled Continue Watching). httpx refuses the empty token,
                # which logged one "failed" per title.
                old = self._cache_any_age(cache_key)
                if old is not None:
                    return old
                raise TmdbNotConfigured("no TMDB key yet")

            client = self._client
            self.network_fetches += not behind
            try:
                resp = await client.get(
                    path,
                    params=params,
                    headers={"Authorization": f"Bearer {self._effective_key()}"},
                )
                resp.raise_for_status()
            except httpx.HTTPStatusError as e:
                if behind:
                    raise
                # 404 is routine (title() probes movie before tv); log only
                # real failures.
                status = e.response.status_code
                old = self._cache_any_age(cache_key) if status >= 500 or status == 429 else None
                if status != 404:
                    log.warning("TMDB %s failed: HTTP %s%s", path, status,
                                "; using the saved copy" if old is not None else "")
                if old is not None:
                    return old
                raise
            except httpx.HTTPError as e:
                self._offline_until = time.monotonic() + OFFLINE_RETRY_S
                if behind:
                    raise
                old = self._cache_any_age(cache_key)
                log.warning("TMDB %s failed: %s%s", path, type(e).__name__,
                            "; using the saved copy" if old is not None else "")
                if old is not None:
                    return old
                raise
            self._offline_until = 0.0
            self._gone.discard(cache_key)
            data = resp.json()
            self._cache_set(cache_key, data, ttl_for(data) if ttl_for else ttl)
            return data

    # -- public API methods --------------------------------------------------

    async def search(self, query: str) -> dict:
        """Search movies + TV in one shot."""
        import asyncio as _aio

        movie_task = self._fetch("search/movie", TTL_HOME, {"query": query})
        tv_task = self._fetch("search/tv", TTL_HOME, {"query": query})
        movie, tv = await _aio.gather(movie_task, tv_task)
        return {"movie": movie.get("results", []), "tv": tv.get("results", [])}

    async def home(self) -> dict:
        """Trending all/week."""
        data = await self._fetch("trending/all/week", TTL_HOME)
        return data

    async def popular(self) -> dict:
        """Popular movies + TV."""
        import asyncio as _aio

        movie, tv = await _aio.gather(
            self._fetch("movie/popular", TTL_HOME),
            self._fetch("tv/popular", TTL_HOME),
        )
        return {"movie": movie.get("results", []), "tv": tv.get("results", [])}

    async def latest(self) -> dict:
        """Latest releases: recently-released movies + recently-aired shows.

        /discover over a recent window (release/air date between 60 days ago
        and today), sorted by popularity. This excludes upcoming titles, which
        carry future release dates - the primary_release_date sort surfaces
        those and ignores the date filters, so a popularity sort is used. The
        date params change daily, so the cache key refreshes the row each day.
        """
        import asyncio as _aio
        from datetime import date, timedelta

        today = date.today()
        window = (today - timedelta(days=60)).isoformat()
        today_s = today.isoformat()
        movie, tv = await _aio.gather(
            self._fetch(
                "discover/movie",
                TTL_HOME,
                {
                    "sort_by": "popularity.desc",
                    "release_date.gte": window,
                    "release_date.lte": today_s,
                },
            ),
            self._fetch(
                "discover/tv",
                TTL_HOME,
                {
                    "sort_by": "popularity.desc",
                    "first_air_date.gte": window,
                    "first_air_date.lte": today_s,
                },
            ),
        )
        return {"movie": movie.get("results", []), "tv": tv.get("results", [])}

    async def anime(self) -> dict:
        """The Anime tab's rows (v0.4.2): TMDB's discover, filtered the way
        seasons.is_anime defines anime (Animation, Japanese). Japanese
        original language, not origin country: Solo Leveling (a Korean
        story) is a Japanese production and counts.

        airing:   shows with an episode between 7 days ago and 7 days ahead
        popular:  by popularity
        new:      first aired / released in the last 90 days
        top:      by rating, at least 300 votes (a handful of 10s can't top it)
        Each but airing is {"movie": [...], "tv": [...]}. The date params
        change daily, so the rows refresh each day; airing every 6 h.
        """
        import asyncio as _aio
        from datetime import date, timedelta

        today = date.today()
        anime = {"with_genres": "16", "with_original_language": "ja"}
        week_ago = (today - timedelta(days=7)).isoformat()
        week_on = (today + timedelta(days=7)).isoformat()
        new_from = (today - timedelta(days=90)).isoformat()
        today_s = today.isoformat()

        def tv(params, ttl=TTL_HOME):
            return self._fetch("discover/tv", ttl, {**anime, **params})

        def movie(params):
            return self._fetch("discover/movie", TTL_HOME, {**anime, **params})

        results = await _aio.gather(
            tv({"sort_by": "popularity.desc", "air_date.gte": week_ago,
                "air_date.lte": week_on}, TTL_ANIME_AIRING),
            tv({"sort_by": "popularity.desc"}),
            movie({"sort_by": "popularity.desc"}),
            tv({"sort_by": "popularity.desc", "first_air_date.gte": new_from,
                "first_air_date.lte": today_s}),
            movie({"sort_by": "popularity.desc", "primary_release_date.gte": new_from,
                   "primary_release_date.lte": today_s}),
            tv({"sort_by": "vote_average.desc", "vote_count.gte": ANIME_TOP_MIN_VOTES}),
            movie({"sort_by": "vote_average.desc", "vote_count.gte": ANIME_TOP_MIN_VOTES}),
            # Each call fails on its own: one slow or failed request leaves
            # its row empty instead of failing the whole tab (review
            # 2026-12-10 §2). _fetch has already logged the failure.
            return_exceptions=True,
        )
        airing, pop_tv, pop_movie, new_tv, new_movie, top_tv, top_movie = (
            [] if isinstance(r, BaseException) else r.get("results", [])
            for r in results)
        return {
            "airing": airing,
            "popular": {"movie": pop_movie, "tv": pop_tv},
            "new": {"movie": new_movie, "tv": new_tv},
            "top": {"movie": top_movie, "tv": top_tv},
        }

    async def recommendations(self, tmdb_id: int, media_type: str) -> list[dict]:
        """TMDB's recommendations for one title (page 1), typed: movie and
        tv ids collide. Each result gets media_type, so the frontend's
        normalizer types it (TMDB usually sends it, but not always)."""
        prefix = "tv" if media_type == "tv" else "movie"
        data = await self._fetch(f"{prefix}/{tmdb_id}/recommendations", TTL_RECOMMENDATIONS)
        out = []
        for it in data.get("results", []) or []:
            if isinstance(it, dict) and it.get("id"):
                out.append({**it, "media_type": it.get("media_type") or prefix})
        return out

    async def genres(self) -> dict:
        """Genre lists for movie + tv."""
        import asyncio as _aio

        movie, tv = await _aio.gather(
            self._fetch("genre/list/movie", TTL_GENRES),
            self._fetch("genre/list/tv", TTL_GENRES),
        )
        return {"movie": movie.get("genres", []), "tv": tv.get("genres", [])}

    async def _details_with_imdb(self, prefix: str, tmdb_id: int,
                                 need_imdb: bool = True) -> dict:
        """Fetch a detail response and fill in imdb_id.

        The TMDB detail response omits imdb_id, and append_to=external_ids is
        not reliably populated for tv (it comes back absent), so the id is
        pulled from the dedicated external_ids endpoint, which is reliable.
        need_imdb=False skips that second request (Continue Watching only
        needs the name and the episode list; a cold TV title is then one
        request, not two).
        """
        # Only tv shows air on a schedule; movies keep TTL_DETAILS.
        ttl_for = airing_ttl if prefix == "tv" else None
        data = await self._fetch(f"{prefix}/{tmdb_id}", TTL_DETAILS, ttl_for=ttl_for)
        if need_imdb and not data.get("imdb_id"):
            # external_ids keeps TTL_DETAILS even for airing shows: the IMDb
            # id never changes.
            ext = await self._fetch(f"{prefix}/{tmdb_id}/external_ids", TTL_DETAILS)
            data["imdb_id"] = ext.get("imdb_id")
        return data

    async def title(self, tmdb_id: int) -> dict:
        """Title details; tries movie first, falls back to tv."""
        try:
            data = await self._details_with_imdb("movie", tmdb_id)
            data["_type"] = "movie"
            return data
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                data = await self._details_with_imdb("tv", tmdb_id)
                data["_type"] = "tv"
                return data
            raise

    async def title_typed(self, tmdb_id: int, media_type: str,
                          need_imdb: bool = True) -> dict:
        """Title details for a known type - no movie-then-tv fallback.

        need_imdb=False: imdb_id may be missing (no external_ids request).
        """
        prefix = "tv" if media_type == "tv" else "movie"
        data = await self._details_with_imdb(prefix, tmdb_id, need_imdb)
        data["_type"] = prefix
        return data

    async def reviews(self, tmdb_id: int) -> dict:
        """Reviews; tries movie first, falls back to tv."""
        import asyncio as _aio

        async def _try_reviews(prefix: str) -> list:
            try:
                data = await self._fetch(f"{prefix}/{tmdb_id}/reviews", TTL_REVIEWS)
                return data.get("results", [])
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    return []
                raise

        movie_reviews = await _try_reviews("movie")
        if movie_reviews:
            return {"results": movie_reviews, "type": "movie"}
        tv_reviews = await _try_reviews("tv")
        return {"results": tv_reviews, "type": "tv"}

    async def episode_groups_full(self, tmdb_id: int, details: dict) -> list[dict]:
        """A show's episode groups with each group's details (sub-groups and
        their episodes), for app.seasons. The list rarely changes
        (TTL_DETAILS); a group's details follow the show (a day or less
        while it airs, so new episodes appear in it)."""
        listing = await self._fetch(f"tv/{tmdb_id}/episode_groups", TTL_DETAILS)
        ttl = airing_ttl(details)
        out = []
        for g in listing.get("results") or []:
            gid = g.get("id")
            if not gid:
                continue
            detail = await self._fetch(f"tv/episode_group/{gid}", ttl)
            out.append({**g, "groups": detail.get("groups") or []})
        return out

    async def alternative_titles(self, tmdb_id: int) -> dict:
        """A show's other titles (with a "Romaji" one for most anime), for
        the anime source search (app/anime_sources.py)."""
        return await self._fetch(f"tv/{tmdb_id}/alternative_titles", TTL_DETAILS)

    async def season_episodes(self, tmdb_id: int, season: int) -> dict:
        """Episodes for a season; each carries still_path, name, overview."""
        return await self._fetch(
            f"tv/{tmdb_id}/season/{season}", TTL_DETAILS, ttl_for=season_ttl
        )

    # -- poster helpers -------------------------------------------------------

    def poster_url(self, path: str | None, size: str = "w342") -> str | None:
        """Build a full poster URL from a TMDB image path."""
        if not path:
            return None
        return f"https://image.tmdb.org/t/p/{size}{path}"

    async def _saved_image(self, path: str, size: str, dest: Path) -> Path | None:
        """The image saved at dest, downloaded first when it's missing or
        older than TTL_POSTER. When that fails, the old copy, else None (the
        route answers 404): raising logged a whole traceback per poster while
        the PC was offline."""
        if dest.parent != self._poster_dir:
            return None  # a name like "../x" (names come from the request)
        old = dest if dest.exists() else None
        if old and time.time() - old.stat().st_mtime < TTL_POSTER:
            return old
        client = self._client
        if client is None:
            return old
        # TMDB's image server needs no key, so it doesn't get ours (the
        # client adds it to every request by default).
        req = client.build_request("GET", f"https://image.tmdb.org/t/p/{size}{path}")
        req.headers.pop("Authorization", None)
        try:
            resp = await client.send(req)
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            log.warning("TMDB image %s%s failed: HTTP %s", size, path, e.response.status_code)
            return old
        except httpx.HTTPError as e:
            # Offline: a page has dozens of posters, and _fetch warns already.
            log.debug("TMDB image %s%s failed: %s", size, path, type(e).__name__)
            return old
        # Written aside, then moved into place: a file cut off by a crash or
        # a full disk was served as the poster for the next 6 months.
        tmp = dest.with_name(dest.name + ".tmp")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(resp.content)
            tmp.replace(dest)
        except OSError as e:
            # Also Windows refusing to replace a file that's being read.
            log.warning("couldn't save %s: %s", dest.name, e)
            tmp.unlink(missing_ok=True)
            return old
        return dest

    async def get_poster(self, tmdb_id: int, poster_path: str | None, size: str = "w342", media_type: str | None = None) -> Path | None:
        """Download + cache a poster to disk. Returns the local file path.

        media_type (movie/tv) is part of the cache filename because TMDB
        shares numeric ids across media types - a movie and a tv show can
        have the same id, so caching by id alone would collide.
        """
        if not poster_path:
            return None

        # Determine extension from URL path
        ext = Path(poster_path).suffix or ".jpg"
        name = f"{tmdb_id}-{media_type}{ext}" if media_type in ("movie", "tv") else f"{tmdb_id}{ext}"
        dest = (self._poster_dir / name) if self._poster_dir else None
        if dest is None:
            return None

        return await self._saved_image(poster_path, size, dest)

    async def get_image(self, path: str | None, key: str, size: str = "w300") -> Path | None:
        """Download + cache an arbitrary TMDB image (e.g. an episode still).

        key is a stable unique filename stem (e.g. "<id>-s1e2"); the file
        extension comes from the image path.
        """
        if not path:
            return None
        ext = Path(path).suffix or ".jpg"
        # Size is part of the filename so a w300 cache never serves a w500 request.
        dest = (self._poster_dir / f"{key}-{size}{ext}") if self._poster_dir else None
        if dest is None:
            return None
        return await self._saved_image(path, size, dest)
