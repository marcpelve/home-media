"""Torbox debrid API client with a debrid_state-backed cache.

Wraps the Torbox REST API (base https://api.torbox.app, Bearer auth). Used by
the /sources/resolve router. Repeated resolve calls for the same hash short-
circuit through the debrid_state table so we do not re-hit the API. The API
key comes from Config and is never logged.

Adding a torrent (2026-12-06): `mylist` is a server-side cached response
unless `bypass_cache=true` is sent, so a torrent added a moment ago was often
missing from it, and every source not already in the account failed with "no
stream link". resolve() now takes the `torrent_id` that createtorrent returns
and polls `mylist?id=<id>&bypass_cache=true` (which returns that one torrent)
until its files are listed. Torbox errors use an envelope
{success: false, error: CODE, detail: message}; they're logged and turned
into a readable reason instead of being swallowed.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

log = logging.getLogger("app.torbox")

# Readable reasons for Torbox's documented error codes
# (https://api-docs.torbox.app/docs/errors, /docs/rate-limits).
_ERROR_REASONS = {
    "ACTIVE_LIMIT": "Torbox: you've reached your limit of active downloads.",
    "MONTHLY_LIMIT": "Torbox: you've reached your monthly download limit.",
    "DOWNLOAD_TOO_LARGE": "Torbox: this download is larger than your plan allows.",
    "BAD_TOKEN": "Torbox rejected the API key. Check it in Settings.",
    "RATE_LIMIT_EXCEEDED": "Torbox rate limit reached. Try again in a minute.",
}

# How long resolve() waits for a newly added torrent to list its files, and
# the pause before each check. Cached torrents usually appear within seconds.
_ADD_WAIT_SECONDS = 15.0
_ADD_POLL_DELAYS = (0.5, 1.0, 1.0, 1.5, 2.0, 2.0, 2.0, 2.5, 2.5)

VIDEO_EXTENSIONS = (".mkv", ".mp4", ".avi", ".m4v", ".ts", ".m2ts", ".mov",
                    ".wmv", ".webm", ".mpg", ".mpeg")

_NETWORK_ERROR = "Couldn't reach Torbox. Check your connection."

# A "not cached" answer is only trusted this long: Torbox caches torrents
# all the time, so a 0 kept forever hid sources that became instant.
NOT_CACHED_TTL_H = 6
# A "cached" one is asked again after a week: Torbox drops torrents nobody
# uses, and an answer kept forever (until v0.4.5) promised sources that then
# couldn't play.
CACHED_TTL_H = 7 * 24
# The source list waits for this check, so it gets less than the client's 30 s.
CHECK_TIMEOUT_S = 10.0


def _utcnow() -> datetime:
    """Now in UTC; a function so tests can move the clock."""
    return datetime.now(timezone.utc)


class TorboxError(Exception):
    """A Torbox API failure, with its error code and detail when given."""

    def __init__(self, step: str, status: int, code: str | None, detail: str | None):
        self.step, self.status, self.code, self.detail = step, status, code, detail
        super().__init__(f"{step}: HTTP {status} {code or ''} {detail or ''}".strip())

    @property
    def reason(self) -> str:
        if self.code in _ERROR_REASONS:
            return _ERROR_REASONS[self.code]
        return f"Torbox error ({self.code or self.status}): {self.detail or 'no details'}"


def _raise_for_torbox(step: str, resp: httpx.Response) -> dict:
    """Return the JSON envelope, or raise TorboxError for an HTTP error status
    or `success: false`. Validation errors (422) use FastAPI's
    {"detail": [...]} shape instead of the envelope."""
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    if resp.status_code >= 400 or body.get("success") is False:
        detail = body.get("detail")
        if not isinstance(detail, str) and detail is not None:
            detail = str(detail)[:300]
        raise TorboxError(step, resp.status_code, body.get("error"), detail)
    return body


# Hashes per checkcached request: Torbox reads them from the query string,
# which caps a request at about 100 (its docs).
CHECK_BATCH = 100


def _cached_hashes(data) -> set[str]:
    """The cached hashes in a checkcached answer: format=list gives a list
    of {hash, name, size}; format=object a dict keyed by hash; nothing
    cached gives null / empty."""
    if isinstance(data, dict):
        return {str(k).lower() for k in data} | {
            str(v.get("hash", "")).lower() for v in data.values() if isinstance(v, dict)}
    if isinstance(data, list):
        return {str(x.get("hash", "")).lower() for x in data if isinstance(x, dict)}
    return set()


def _episode_patterns(season: int, episode: int) -> list[re.Pattern]:
    """Name patterns for one episode: S08E09 / s8e9 / 8x09, not S08E091."""
    return [
        re.compile(rf"(?<![a-z0-9])s0*{season}[ ._-]?e0*{episode}(?!\d)", re.I),
        re.compile(rf"(?<![a-z0-9]){season}x0*{episode}(?!\d)", re.I),
    ]


def _anime_patterns(numbers: dict) -> list[list[re.Pattern]]:
    """Name patterns for an anime episode, most specific first (v0.4.0):
      1. S02E01 / 2x01 for the real and TMDB numbering;
      2. "S2 - 01" (season + dash, a common fansub style);
      3. the absolute number: "- 26", "E26", "EP26" (a whole-series pack);
      4. the plain episode number, "- 01", "E01", for a one-season pack.
    Each tier is tried in turn, so a whole-series pack numbered 01-37 finds
    "- 26" before "- 01" (which there is season 1's first episode)."""
    ds, de = numbers["display"]
    ts, te = numbers["tmdb"]
    absolute = numbers.get("absolute")

    def dash_or_e(n):
        return [
            re.compile(rf"(?:^|[ _.\])\]])-[ _.]*0*{n}(?:v\d+)?(?=$|[ _.\[\(])", re.I),
            re.compile(rf"(?<![a-z0-9])(?:e|ep|episode)[ ._]?0*{n}(?:v\d+)?(?!\d)", re.I),
        ]

    tiers = [_episode_patterns(ds, de) + _episode_patterns(ts, te),
             [re.compile(rf"(?<![a-z0-9])s0*{ds}[ _.]*-[ _.]*0*{de}(?:v\d+)?(?!\d)", re.I)]]
    if absolute and absolute != de:
        tiers.append(dash_or_e(absolute))
    tiers.append(dash_or_e(de))
    return tiers


# "S01E01E02", "S01E01-E03", "S01E01-02": one file, several episodes.
_MULTI_EP = re.compile(
    r"(?<![a-z0-9])s(\d{1,3})[ ._-]?e(\d{1,4})"
    r"((?:[ ._]?[-&+]?[ ._]?e\d{1,4})+|-\d{1,3}(?![0-9a-z]))", re.I)
_ANY_SXE = re.compile(r"(?<![a-z0-9])(?:s\d{1,3}[ ._-]?e\d|\d{1,2}x\d{2})", re.I)
_FOLDER_SEASON = re.compile(r"(?<![a-z0-9])(?:season[ ._-]*|s)(\d{1,2})(?![0-9])", re.I)
# Numbers in a file name that are never an episode: 1080p, x264, 10bit, a
# year, 5.1.
_NOISE = re.compile(r"\d{3,4}[pi]|[xh][ ._]?26[45]|\d+[ ._-]?bit|(?<!\d)(?:19|20)\d\d(?!\d)"
                    r"|(?<!\d)[257]\.[01](?!\d)", re.I)


def _holds_episode(leaf: str, season: int, episode: int) -> bool:
    """A file with several episodes in its name that has this one."""
    for m in _MULTI_EP.finditer(leaf):
        if int(m.group(1)) != season:
            continue
        nums = [int(m.group(2)), *(int(n) for n in re.findall(r"\d+", m.group(3)))]
        # "E01-E03" is a range; an unlikely long one is just its two ends.
        if 0 < nums[-1] - nums[0] <= 5:
            nums = range(nums[0], nums[-1] + 1)
        if episode in nums:
            return True
    return False


def _pick_by_loose_name(files: list[dict], path, leaf, season: int, episode: int) -> dict | None:
    """The episode in a pack whose files don't say S01E02: "102", "Episode 2",
    "Show - 02", "02 - Title". These numbers can mean something else ("24 -
    101.mkv", "Part 2"), so a style only counts when exactly one file has it."""
    def folder_season(f):
        marks = _FOLDER_SEASON.findall(path(f).replace("\\", "/").rpartition("/")[0])
        return int(marks[-1]) if marks else None

    pool = [f for f in files if not _ANY_SXE.search(leaf(f))]
    # "Season 1/02.mkv" and "Season 2/02.mkv": only the wanted season's.
    if any(folder_season(f) is not None for f in pool):
        pool = [f for f in pool if folder_season(f) == season]
    names = [(f, _NOISE.sub(" ", leaf(f).rpartition(".")[0])) for f in pool]
    for pat in (rf"(?<![a-z0-9]){season}{episode:02d}(?![0-9a-z])",
                rf"(?<![a-z])(?:episode|ep|e|part|pt)[ ._-]*0*{episode}(?![0-9])",
                rf"(?:^|[ _.\])])-[ _.]*0*{episode}(?=$|[ _.\[(])",
                rf"^0*{episode}(?=[ ._-]|$)"):
        hits = [f for f, n in names if re.search(pat, n, re.I)]
        if len(hits) == 1:
            return hits[0]
    return None


def pick_file(files: list[dict], season: int | None = None,
              episode: int | None = None, numbers: dict | None = None) -> dict | None:
    """The file to play or download from a torrent's file list.

    Only video files count, and samples/extras are skipped. With an episode,
    a file whose name matches it wins (largest if several); without one, the
    largest video file. None when several videos are there and none can be
    told to be the episode: another one is worse than nothing. Falls back to
    the first file if nothing looks like a video. numbers (an anime episode's
    seasons.episode_numbers) adds the anime name styles, in order.
    """
    if not files:
        return None

    def name(f):
        return str(f.get("name") or "")

    videos = [f for f in files
              if name(f).lower().endswith(VIDEO_EXTENSIONS)
              and not re.search(r"(?<![a-z])(sample|trailer)(?![a-z])", name(f), re.I)]
    if not videos:
        return files[0]
    by_size = sorted(videos, key=lambda f: f.get("size") or 0, reverse=True)
    def leaf(f):
        # Match on the file's own name, not its folder (a season-pack folder
        # name like "Show.S08" must not decide the episode).
        return name(f).replace("\\", "/").rsplit("/", 1)[-1]

    tiers = []
    if numbers is not None:
        tiers = _anime_patterns(numbers)
    elif season is not None and episode is not None:
        tiers = [_episode_patterns(season, episode)]
    for pats in tiers:
        matches = [f for f in by_size if any(p.search(leaf(f)) for p in pats)]
        if matches:
            return matches[0]
    if len(videos) > 1 and (numbers is not None or tiers):
        # A pack without the episode: never play another one. An anime pack
        # named "Season 3" held episodes 3, 4, 5 and 12 only, and the
        # largest file (S03E05) played for S3E2 (the user, 2026-12-09).
        # Every other show did the same until v0.4.5.
        if numbers is not None:
            return None
        multi = [f for f in by_size if _holds_episode(leaf(f), season, episode)]
        return multi[0] if multi else _pick_by_loose_name(by_size, name, leaf, season, episode)
    return by_size[0]


class TorboxClient:
    """Async Torbox client with a debrid_state cache for resolve results."""

    def __init__(
        self,
        api_key: str,
        db_path: str | Path,
        base_url: str = "https://api.torbox.app",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._db_path = str(db_path)
        self._base_url = base_url
        self._client = client
        self._owns_client = client is None
        self._locks: dict[str, asyncio.Lock] = {}

    async def __aenter__(self) -> "TorboxClient":
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=30.0,
            )
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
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
        """Store the API key in the settings table (in-app auth)."""
        self._set_setting("torbox_api_key", key.strip())

    def get_key(self) -> str | None:
        """The API key stored in the settings table, if any."""
        return self._get_setting("torbox_api_key")

    def clear_key(self) -> None:
        """Remove the stored API key."""
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute("DELETE FROM settings WHERE key = 'torbox_api_key'")
            conn.commit()
        finally:
            conn.close()

    def _effective_key(self) -> str:
        """Key used for requests: the settings-table key wins over the
        .env-supplied key, so a key saved in-app takes effect immediately."""
        return self.get_key() or self._api_key

    def is_configured(self) -> bool:
        return bool(self._effective_key())

    def _auth_headers(self) -> dict:
        return {"Authorization": f"Bearer {self._effective_key()}"}

    async def validate(self, key: str) -> bool:
        """Check that an API key is accepted by Torbox (GET /mylist)."""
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
                "/v1/api/torrents/mylist",
                headers={"Authorization": f"Bearer {key}"},
            )
            return resp.status_code == 200
        finally:
            if created:
                await client.aclose()

    # -- debrid_state cache --------------------------------------------------

    def _state_get(self, hash: str) -> sqlite3.Row | None:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(
                "SELECT * FROM debrid_state WHERE hash = ?", (hash,)
            ).fetchone()
        finally:
            conn.close()

    def _state_upsert(self, hash: str, cached: int, torbox_added: int, note: str | None) -> None:
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute(
                "INSERT INTO debrid_state "
                "(hash, cached, torbox_added, added_at, note, checked_at) "
                "VALUES (?, ?, ?, datetime('now'), ?, datetime('now')) "
                "ON CONFLICT(hash) DO UPDATE SET "
                "cached = excluded.cached, torbox_added = excluded.torbox_added, "
                "note = excluded.note, checked_at = excluded.checked_at",
                (hash, cached, torbox_added, note),
            )
            conn.commit()
        finally:
            conn.close()

    # -- core fetch ----------------------------------------------------------

    async def _get(self, path: str, params: dict | None = None):
        """GET a Torbox path; return the `data` field of the JSON envelope.

        Raises TorboxError on an HTTP error or `success: false`."""
        client = self._client
        kwargs = {"timeout": CHECK_TIMEOUT_S} if path.endswith("/checkcached") else {}
        resp = await client.get(path, params=params, headers=self._auth_headers(), **kwargs)
        return _raise_for_torbox(path.rsplit("/", 1)[-1], resp).get("data")

    # -- public API methods --------------------------------------------------

    @staticmethod
    def _is_fresh(row) -> bool:
        """Is a stored answer recent enough to use (CACHED_TTL_H,
        NOT_CACHED_TTL_H)? checked_at is SQLite's datetime('now'): UTC
        'YYYY-MM-DD HH:MM:SS'."""
        checked_at = row["checked_at"]
        if not checked_at:
            return False
        try:
            when = datetime.strptime(checked_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except ValueError:
            return False
        return _utcnow() - when < timedelta(
            hours=CACHED_TTL_H if row["cached"] else NOT_CACHED_TTL_H)

    async def check_cached(self, hash: str) -> bool:
        """Is this hash in the debrid? Short-circuits via debrid_state.

        A stored answer is trusted until it's too old (_is_fresh), then
        Torbox is asked again. If that re-check fails, the old answer is
        kept (checked_at untouched, so the next call retries)."""
        row = self._state_get(hash)
        if row is not None and self._is_fresh(row):
            return bool(row["cached"])

        try:
            data = await self._get("/v1/api/torrents/checkcached", params={"hash": hash})
        except Exception as e:
            if row is None:
                raise
            log.warning("torbox: re-check of a hash failed (%s); keeping %s",
                        type(e).__name__, row["cached"])
            return bool(row["cached"])
        cached = bool(data)
        self._state_upsert(hash, 1 if cached else 0, 0, None)
        return cached

    async def check_cached_many(self, hashes: list[str]) -> dict[str, bool]:
        """check_cached for a whole source list in one request per 100 new
        hashes (Torbox takes a comma-separated list; format=list returns
        the cached ones), instead of one request per source: an anime list
        is 30-60 sources, and those requests queued behind each other.
        Known answers short-circuit through debrid_state as in
        check_cached. If Torbox refuses a batch as a bad request, its hashes
        are checked one by one, and a hash whose check fails counts as not
        cached. Any other failure (Torbox down, slow, rate limited) would
        fail for each of them too, up to the timeout every time, so the rest
        keep what's stored, or count as not cached for this answer."""
        out: dict[str, bool] = {}
        ask: list[str] = []
        for h in dict.fromkeys(hashes):
            row = self._state_get(h)
            if row is not None:
                out[h] = bool(row["cached"])
            if row is None or not self._is_fresh(row):
                ask.append(h)
        for i in range(0, len(ask), CHECK_BATCH):
            chunk = ask[i:i + CHECK_BATCH]
            try:
                data = await self._get("/v1/api/torrents/checkcached",
                                       params={"hash": ",".join(chunk), "format": "list"})
            except Exception as e:
                if not (isinstance(e, TorboxError) and e.status in (400, 413, 414, 422)):
                    log.warning("torbox: cached check of %d failed (%s); using what's known",
                                len(ask) - i, e if isinstance(e, TorboxError) else type(e).__name__)
                    for h in ask[i:]:
                        out.setdefault(h, False)
                    break
                log.warning("torbox: batch cached check of %d refused (%s); one by one",
                            len(chunk), e)
                for h in chunk:
                    try:
                        out[h] = await self.check_cached(h)
                    except Exception:
                        out[h] = False
                continue
            cached = _cached_hashes(data)
            for h in chunk:
                c = h.lower() in cached
                self._state_upsert(h, 1 if c else 0, 0, None)
                out[h] = c
        return out

    async def find_in_account(self, hash: str, bypass_cache: bool = False) -> dict | None:
        """Find a torrent in our account by hash (case-insensitive).

        bypass_cache asks Torbox for fresh data; its mylist is otherwise a
        cached response that can miss a torrent added moments ago."""
        params = {"bypass_cache": "true"} if bypass_cache else None
        data = await self._get("/v1/api/torrents/mylist", params=params)
        if not isinstance(data, list):
            return None
        h = str(hash).lower()
        for t in data:
            if isinstance(t, dict) and str(t.get("hash", "")).lower() == h:
                return t
        return None

    async def get_torrent(self, torrent_id) -> dict | None:
        """One torrent of our account by id, fresh (bypass_cache).

        With `id`, mylist returns a single object rather than a list; a list
        is handled too in case that changes."""
        data = await self._get(
            "/v1/api/torrents/mylist",
            params={"id": torrent_id, "bypass_cache": "true"},
        )
        if isinstance(data, dict):
            return data
        if isinstance(data, list):
            for t in data:
                if isinstance(t, dict) and str(t.get("id")) == str(torrent_id):
                    return t
        return None

    async def add_to_account(self, magnet: str) -> dict:
        """Add a torrent to the account via its magnet link.

        Field name `magnet` verified against the live API. On success `data`
        holds `torrent_id`, `hash` and `name` (Torbox changelog, Jan 2024).
        Raises TorboxError on failure (e.g. ACTIVE_LIMIT).
        """
        client = self._client
        resp = await client.post(
            "/v1/api/torrents/createtorrent",
            data={"magnet": magnet},
            headers=self._auth_headers(),
        )
        data = _raise_for_torbox("createtorrent", resp).get("data")
        return data if isinstance(data, dict) else {}

    async def request_download(self, torrent_id: int, file_id: int) -> str | None:
        """Get a direct HTTP download URL for a specific file."""
        client = self._client
        resp = await client.get(
            "/v1/api/torrents/requestdl",
            params={
                "token": self._effective_key(),
                "torrent_id": torrent_id,
                "file_id": file_id,
            },
            headers=self._auth_headers(),
        )
        return self._extract_url(_raise_for_torbox("requestdl", resp).get("data"))

    @staticmethod
    def _extract_url(data) -> str | None:
        """requestdl `data` is underspecified; handle str/dict/list defensively."""
        if isinstance(data, str):
            return data
        if isinstance(data, dict):
            for k in ("url", "download_url"):
                if isinstance(data.get(k), str):
                    return data[k]
            for v in data.values():
                if isinstance(v, str) and v.startswith("http"):
                    return v
        if isinstance(data, list):
            for v in data:
                if isinstance(v, str) and v.startswith("http"):
                    return v
        return None

    async def create_stream(self, torrent_id: int, file_id: int) -> str | None:
        """Get a presigned token for streaming a file."""
        data = await self._get(
            "/v1/api/stream/createstream",
            params={"id": torrent_id, "file_id": file_id},
        )
        if isinstance(data, dict):
            return data.get("token") or data.get("presigned_token")
        if isinstance(data, str):
            return data
        return None

    async def get_stream_data(self, presigned_token: str) -> dict:
        """Resolve a presigned token to stream data."""
        data = await self._get(
            "/v1/api/stream/getstreamdata",
            params={"token": self._effective_key(), "presigned_token": presigned_token},
        )
        return data if isinstance(data, dict) else {}

    # -- high-level resolve --------------------------------------------------

    async def _sleep(self, seconds: float) -> None:
        # A method so tests can skip the waits.
        await asyncio.sleep(seconds)

    async def _wait_for_files(self, hash: str, torrent_id) -> dict | None:
        """Poll a just-added torrent until Torbox lists its files.

        By id when createtorrent returned one, else by hash; both bypass
        Torbox's mylist cache. Bounded by _ADD_WAIT_SECONDS."""
        deadline = time.monotonic() + _ADD_WAIT_SECONDS
        last = None
        for delay in _ADD_POLL_DELAYS:
            await self._sleep(delay)
            try:
                if torrent_id is not None:
                    last = await self.get_torrent(torrent_id)
                if not last or not last.get("files"):
                    last = await self.find_in_account(hash, bypass_cache=True) or last
            except TorboxError as e:
                log.warning("resolve %s: polling the new torrent failed: %s", hash[:12], e)
            except httpx.HTTPError as e:
                log.warning("resolve %s: polling the new torrent failed: %s", hash[:12],
                            type(e).__name__)
            if last and last.get("files"):
                return last
            if time.monotonic() >= deadline:
                break
        return last

    async def resolve(self, hash: str) -> dict:
        """Resolve a hash to debrid status + our account's torrent/files.

        When the hash is cached on the debrid but not yet in our account,
        it is added via its magnet link so a download URL can be issued.
        `error` is a readable reason when no torrent with files was found.
        """
        result = {"hash": hash, "cached": False, "torrent_id": None, "files": [],
                  "error": None}
        try:
            cached = await self.check_cached(hash)
        except TorboxError as e:
            log.warning("resolve %s: checkcached failed: %s", hash[:12], e)
            result["error"] = e.reason
            return result
        except httpx.HTTPError as e:
            log.warning("resolve %s: checkcached failed: %s", hash[:12], type(e).__name__)
            result["error"] = _NETWORK_ERROR
            return result
        result["cached"] = cached
        if not cached:
            result["error"] = "This source isn't cached on Torbox. Try a cached source."
            return result

        try:
            torrent = await self.find_in_account(hash, bypass_cache=True)
        except TorboxError as e:
            log.warning("resolve %s: mylist failed: %s", hash[:12], e)
            result["error"] = e.reason
            return result
        except httpx.HTTPError as e:
            log.warning("resolve %s: mylist failed: %s", hash[:12], type(e).__name__)
            result["error"] = _NETWORK_ERROR
            return result

        if not torrent or not torrent.get("files"):
            torrent_id = torrent.get("id") if torrent else None
            if not torrent:
                # Cached on the debrid but absent from our account: add it.
                try:
                    created = await self.add_to_account(f"magnet:?xt=urn:btih:{hash}")
                except TorboxError as e:
                    log.warning("resolve %s: createtorrent failed: %s", hash[:12], e)
                    result["error"] = e.reason
                    return result
                except httpx.HTTPError as e:
                    log.warning("resolve %s: createtorrent failed: %s", hash[:12],
                                type(e).__name__)
                    result["error"] = _NETWORK_ERROR
                    return result
                torrent_id = created.get("torrent_id", created.get("id"))
                log.info("resolve %s: added to Torbox (torrent_id %s)", hash[:12], torrent_id)
            torrent = await self._wait_for_files(hash, torrent_id)

        if not torrent or not torrent.get("files"):
            log.warning("resolve %s: torrent not ready after %.0f s", hash[:12],
                        _ADD_WAIT_SECONDS)
            result["error"] = ("Torbox is still preparing this torrent. "
                               "Try again in a moment.")
            if torrent:
                result["torrent_id"] = torrent.get("id")
            return result

        result["torrent_id"] = torrent.get("id")
        result["files"] = [
            {
                "file_id": f.get("id"),
                "name": f.get("name") or f.get("short_name"),
                "size": f.get("size"),
                "mimetype": f.get("mimetype"),
            }
            for f in (torrent.get("files") or [])
            if isinstance(f, dict)
        ]
        self._state_upsert(hash, 1, 1, None)
        return result
