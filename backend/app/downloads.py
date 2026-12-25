"""Download manager: queues debrid file downloads to local disk.

Tracks each download in the `downloads` table and resumes partial files via
HTTP Range. Runs downloads as background asyncio tasks. The destination
directory defaults to Config.download_dir (or ./downloads).

Files are named per title and episode, not by the torrent's file name:
  movies  <Title> (<Year>)/<Title> (<Year>).<ext>
  shows   <Title>/Season NN/<Title> SNNEMM.<ext>
Torrent file names repeat across releases ("Episode 01.mkv"), and a resume
appends to whatever file is already at the destination, so a shared name
used to merge two downloads into one corrupted file.

A full disk: a download that wouldn't fit isn't started (_check_space). One
that fills the disk anyway fails like any other: its partial file stays, for
a retry to go on from, until the download is removed. Only its end is cut off
(_make_room): without any room SQLite can't even read the database.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import os
import re
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app import tls
from app.db import get_db
from app.title_identity import resolve_type
from app.torbox import is_video

log = logging.getLogger("app.downloads")

# Progress is kept in memory and written to the DB at most this often:
# writing per chunk meant one commit per 64 KB (~320k for a 20 GB file), on
# the event loop, stalling every other request while a download ran.
PROGRESS_WRITE_INTERVAL_S = 1.0
CHUNK_BYTES = 1 << 20
# The longest downloads wait for one source lookup (paused_for_lookup). A
# lookup takes about 5 s (the scrape limit), nyaa's up to 9 s; servers drop
# a connection that isn't read for much longer (nginx: 60 s).
LOOKUP_PAUSE_MAX_S = 15.0
ERROR_MAX_CHARS = 200
STOPPED_ON_CLOSE = "Stopped when the app closed"
# A row that says it's running while no task is.
STOPPED = "The download stopped. Try it again."
RUNNING = ("queued", "downloading")
# Left free on the disk: watch progress, the log and Windows need room too.
KEEP_FREE_BYTES = 2 * 1024 ** 3
# Cut off a partial file that filled the disk; a retry fetches it again.
ROOM_BYTES = 256 * 1024 ** 2

# Windows rejects these in file names; trailing dots/spaces are dropped too.
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL",
             *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_NAME_MAX = 100


class DownloadRefused(Exception):
    """Not started. The message is shown to the user."""


class NoSpace(DownloadRefused):
    """It wouldn't fit on the disk."""


def _gb(n: float) -> str:
    # 1024-based, as Windows and the Downloads page show sizes.
    return f"{max(0.0, n) / 1024 ** 3:.1f} GB"


def _free_bytes(folder: Path) -> int | None:
    """Free space where *folder* is, or will be; None when Windows won't say."""
    for p in (folder, *folder.parents):
        if p.exists():
            try:
                return shutil.disk_usage(p).free
            except OSError as e:
                log.warning("couldn't read the free space of %s: %s", p, e)
                return None
    return None


def _clean_name(name: str | None) -> str:
    """A title as a safe Windows file/folder name ('' if nothing is left)."""
    if not name:
        return ""
    s = _ILLEGAL.sub("", name)
    s = re.sub(r"\s+", " ", s).strip().rstrip(". ")
    s = s[:_NAME_MAX].rstrip(". ")
    if s.split(".")[0].upper() in _RESERVED:
        s = "_" + s
    return s


def _error_text(exc: BaseException) -> str:
    """A short, readable reason for the Failed list."""
    if isinstance(exc, httpx.HTTPStatusError):
        msg = f"HTTP {exc.response.status_code} from the download server"
    elif isinstance(exc, httpx.TimeoutException):
        msg = "Connection timed out"
    elif isinstance(exc, httpx.HTTPError):
        msg = f"Couldn't reach the download server: {exc}"
    elif (_disk_full(exc) or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL):
        msg = "Disk full"
    elif isinstance(exc, OSError):
        msg = f"Couldn't write the file: {exc.strerror or exc}"
    else:
        msg = str(exc) or type(exc).__name__
    return msg[:ERROR_MAX_CHARS]


def _disk_full(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and exc.errno == errno.ENOSPC


def _make_room(dest: Path) -> None:
    """Give the last ROOM_BYTES of a partial file back to a full disk."""
    try:
        size = dest.stat().st_size
        os.truncate(dest, max(0, size - ROOM_BYTES))
    except OSError as e:
        log.warning("couldn't make room on the disk: %s", e)


def _unlink_quietly(path: str) -> None:
    """Delete a download's file; a failure (still open elsewhere, e.g. mpv
    playing it) is logged, never raised into the request."""
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as e:
        log.warning("couldn't delete %s: %s", path, e)


class DownloadManager:
    """Manages debrid file downloads with progress + Range resume."""

    def __init__(
        self,
        db_path: str | Path,
        dest_dir: str | Path | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._db_path = str(db_path)
        self._dest_dir = Path(dest_dir) if dest_dir else Path("downloads")
        self._client = client
        self._owns_client = client is None
        self._tasks: dict[int, asyncio.Task] = {}
        self._speeds: dict[int, float] = {}
        self._progress: dict[int, float] = {}
        # Bytes each running download still has to write, once known.
        self._left: dict[int, int] = {}
        # Row changes the database didn't take (a full disk, usually), by id:
        # what the readers here go by, until _flush_unsaved writes them.
        self._unsaved: dict[int, dict] = {}
        # Why a task was cancelled, set before t.cancel(); a cancel without
        # one is the app shutting down.
        self._cancel_reasons: dict[int, str] = {}
        # Cleared while a source lookup runs (paused_for_lookup): downloads
        # stop reading until it's set again.
        self._go = asyncio.Event()
        self._go.set()
        self._lookups = 0
        self._paused_since = 0.0

    async def __aenter__(self) -> "DownloadManager":
        if self._client is None:
            self._client = httpx.AsyncClient(verify=tls.context(), timeout=60.0,
                                             follow_redirects=True)
        self._dest_dir.mkdir(parents=True, exist_ok=True)
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
        tasks = list(self._tasks.values())
        for t in tasks:
            t.cancel()
        # Let each cancelled task record why it stopped before the DB and
        # the client go away.
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._flush_unsaved()
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    # -- db helpers ----------------------------------------------------------

    def _db_update(self, dl_id: int, **fields) -> None:
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [dl_id]
        conn = get_db(self._db_path)
        try:
            conn.execute(f"UPDATE downloads SET {sets} WHERE id = ?", vals)
            conn.commit()
        finally:
            conn.close()

    def _save(self, dl_id: int, **fields) -> None:
        """_db_update for the download itself: never raises. What can't be
        written now is remembered and written later."""
        waiting = self._unsaved.pop(dl_id, None)
        fields = {**(waiting or {}), **fields}
        try:
            self._db_update(dl_id, **fields)
        except sqlite3.Error as e:
            self._unsaved[dl_id] = fields
            if waiting is None:  # not once a second
                log.warning("download %s: couldn't save its row yet: %s", dl_id, e)

    def _flush_unsaved(self) -> None:
        for dl_id in list(self._unsaved):
            try:
                self._db_update(dl_id, **self._unsaved[dl_id])
            except sqlite3.Error:
                return  # still no room; the next look tries again
            del self._unsaved[dl_id]

    def _current(self, row) -> dict:
        """A row as it really is: with what couldn't be saved, and failed
        when it says it's running but nothing is."""
        d = dict(row)
        d.update(self._unsaved.get(d["id"], {}))
        if d["status"] in RUNNING and d["id"] not in self._tasks:
            d.update(status="failed", error=STOPPED)
        return d

    def _fail(self, dl_id: int, reason: str) -> None:
        log.warning("download %s failed: %s", dl_id, reason)
        self._save(dl_id, status="failed", error=reason[:ERROR_MAX_CHARS])

    def _check_space(self, dest: Path, size: int | None, have: int,
                     dl_id: int | None = None) -> None:
        """Raises NoSpace unless *size* more bytes fit, next to what the other
        downloads still have to write, with KEEP_FREE_BYTES to spare. have:
        the size of the file already there, which it goes on from or
        replaces. An unknown size only has to leave that spare room."""
        free = _free_bytes(dest.parent)
        if free is None:
            return
        others = sum(n for i, n in self._left.items() if i != dl_id)
        free -= others
        need = max(0, (size or 0) - have)
        if free >= need + KEEP_FREE_BYTES:
            return
        log.warning("not enough space for %s: needs %s, %s free", dest.name,
                    _gb(need) if size else "?", _gb(free))
        after = " after the downloads that are running" if others else ""
        raise NoSpace(
            f"Not enough disk space. This needs {_gb(need)} plus {_gb(KEEP_FREE_BYTES)} to "
            f"spare, and {_gb(free)} is free{after}." if size else
            f"Not enough disk space. Only {_gb(free)} is free{after}, and "
            f"{_gb(KEEP_FREE_BYTES)} has to stay free.")

    def reset_interrupted(self) -> int:
        """Mark downloads left queued/downloading by a previous run as failed.

        Downloads run inside the backend, so quitting (or a crash) stops them,
        and the rows stayed "downloading" forever: the dedupe in start()
        then blocked that title/episode from ever downloading again. Called
        once at startup, before anything can start a new download.
        """
        conn = get_db(self._db_path)
        try:
            n = conn.execute(
                "UPDATE downloads SET status = 'failed', error = ? "
                "WHERE status IN ('queued', 'downloading')",
                (STOPPED_ON_CLOSE,),
            ).rowcount
            conn.commit()
        finally:
            conn.close()
        if n:
            log.info("marked %d interrupted download(s) as failed", n)
        return n

    # -- naming --------------------------------------------------------------

    @staticmethod
    def _leaf(filename: str | None, file_url: str) -> str:
        if filename:
            # Torrent file paths include directory components
            # (e.g. "Show.S01/Show.S01E01.mkv") — keep only the leaf.
            return Path(filename).name
        name = Path(urlparse(file_url).path).name
        return name or "download"

    def _dest_for(self, conn, hash: str, leaf: str, title_id: int,
                  media_type: str | None, season: int | None,
                  episode: int | None) -> Path:
        """Deterministic destination for one title/episode (see module doc).
        season/episode are the numbers to name it by: the anime layout's
        when it has one (start passes display_*), else TMDB's."""
        ext = Path(leaf).suffix
        row = None
        if title_id and media_type:
            row = conn.execute(
                "SELECT title, year FROM titles WHERE tmdb_id = ? AND type = ?",
                (title_id, media_type),
            ).fetchone()
        name = _clean_name(row["title"]) if row is not None else ""
        if not name:
            # No title metadata: still never share a bare torrent file name.
            return self._dest_dir / f"{hash[:8]}-{leaf}"
        if media_type == "tv":
            folder = self._dest_dir / name
            if season is not None:
                folder = folder / f"Season {season:02d}"
                stem = f"{name} S{season:02d}" + (
                    f"E{episode:02d}" if episode is not None else "")
            else:
                stem = f"{name} E{episode:02d}" if episode is not None else name
            return folder / f"{stem}{ext}"
        label = f"{name} ({row['year']})" if row["year"] else name
        return self._dest_dir / label / f"{label}{ext}"

    # -- public API ----------------------------------------------------------

    def start(
        self,
        hash: str,
        file_url: str,
        title_id: int = 0,
        episode: int | None = None,
        size_bytes: int | None = None,
        filename: str | None = None,
        media_type: str | None = None,
        season: int | None = None,
        display_season: int | None = None,
        display_episode: int | None = None,
    ) -> int:
        """Queue a download; returns the downloads.id. Runs in a background task.
        Raises DownloadRefused, before anything is changed, when it isn't a
        video or wouldn't fit.

        display_season/display_episode: an anime episode's numbers in its
        season layout (v0.4.0). They name the file ("Season 02/... S02E01")
        and label it; everything else keys on TMDB's season/episode."""
        leaf = self._leaf(filename, file_url)
        # The name comes from the torrent, and its extension is kept.
        if not is_video(leaf):
            log.warning("refused a download that isn't a video: %s", Path(leaf).suffix or "?")
            raise DownloadRefused("This isn't a video file. Try another source.")
        self._flush_unsaved()
        conn = get_db(self._db_path)
        try:
            # (title_id, type) names the title; movie and tv ids collide.
            media_type = resolve_type(conn, title_id, media_type, season, episode)
            if media_type == "movie":
                season = None
            # Dedupe: an in-progress download for the same (title, season,
            # episode) is returned instead of starting a duplicate.
            if title_id:
                rows = conn.execute(
                    "SELECT * FROM downloads WHERE title_id = ? AND type = ? "
                    "AND season IS ? AND episode IS ? "
                    "AND status IN ('queued', 'downloading')",
                    (title_id, media_type, season, episode),
                ).fetchall()
                for r in rows:
                    if self._current(r)["status"] in RUNNING:
                        return r["id"]

            if media_type != "tv" or display_season is None or display_episode is None:
                display_season = display_episode = None
            dest = self._dest_for(conn, hash, leaf,
                                  title_id, media_type,
                                  display_season if display_season is not None else season,
                                  display_episode if display_episode is not None else episode)
            # Another title that cleans to the same name (rare) must not
            # share the file: tag ours with the TMDB id.
            clash = conn.execute(
                "SELECT * FROM downloads WHERE file_path = ? "
                "AND status != 'failed' AND NOT (title_id = ? AND type IS ? "
                "AND season IS ? AND episode IS ?)",
                (str(dest), title_id, media_type, season, episode),
            ).fetchall()
            if any(self._current(r)["status"] != "failed" for r in clash):
                dest = dest.with_name(f"{dest.stem} [{title_id}]{dest.suffix}")

            # A failed earlier attempt at the same file is superseded by this
            # one. Resume its partial file only if it was the same torrent
            # (same hash): bytes from a different release would corrupt it.
            prior = [r for r in conn.execute(
                "SELECT * FROM downloads WHERE file_path = ? AND status != 'done'",
                (str(dest),),
            ) if self._current(r)["status"] == "failed"]
            resume = any(r["hash"] == hash for r in prior)
            have = dest.stat().st_size if dest.exists() else 0
            self._check_space(dest, size_bytes, have)
            if prior:
                # Drop only the rows: the file is this download's now. (Their
                # Remove button would otherwise delete the new file.)
                conn.execute(
                    f"DELETE FROM downloads WHERE id IN "
                    f"({','.join('?' * len(prior))})",
                    [r["id"] for r in prior],
                )
                for r in prior:
                    self._unsaved.pop(r["id"], None)

            cur = conn.execute(
                "INSERT INTO downloads (title_id, type, season, episode, hash, "
                "file_path, size_bytes, status, progress, display_season, "
                "display_episode) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', 0, ?, ?)",
                (title_id, media_type, season, episode, hash, str(dest),
                 size_bytes, display_season, display_episode),
            )
            dl_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        if dl_id is None:
            raise RuntimeError("download insert failed")
        if size_bytes:
            self._left[dl_id] = max(0, size_bytes - (have if resume else 0))
        self._tasks[dl_id] = asyncio.create_task(
            self._download(dl_id, file_url, size_bytes, dest, resume)
        )
        return dl_id

    async def wait_all(self) -> None:
        """Await all in-flight download tasks (used by tests)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    @contextlib.contextmanager
    def paused_for_lookup(self):
        """Downloads stop reading while a source lookup runs (review
        2026-12-09 §2). Two downloads at ~110 MB/s together left the
        scrapers no bandwidth: every provider timed out and the lookup
        found nothing. Not reading fills the socket's buffer, so the server
        stops sending within a moment; the connection stays open and the
        download carries on afterwards. Never longer than LOOKUP_PAUSE_MAX_S
        in all, so a stuck lookup can't stall downloads (or let a server
        time the connection out)."""
        if self._lookups == 0:
            self._paused_since = time.monotonic()
        self._lookups += 1
        self._go.clear()
        try:
            yield
        finally:
            self._lookups -= 1
            if self._lookups == 0:
                self._go.set()

    def row_state(self, dl_id: int) -> dict | None:
        """A download's status and error, or None once its row is gone."""
        conn = get_db(self._db_path)
        try:
            row = conn.execute("SELECT id, status, error FROM downloads WHERE id = ?",
                               (dl_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        d = self._current(row)
        return {"status": d["status"], "error": d["error"]}

    def is_active(self, dl_id: int) -> bool:
        return dl_id in self._tasks

    def active_count(self) -> int:
        """Downloads running now (each start() runs at once)."""
        return len(self._tasks)

    def has_episode(self, title_id: int, media_type: str, season: int | None,
                    episode: int | None) -> bool:
        """Whether the episode is downloaded or downloading (a failed row
        doesn't count: trying again is the point)."""
        conn = get_db(self._db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM downloads WHERE title_id = ? AND type = ? "
                "AND season IS ? AND episode IS ?",
                (title_id, media_type, season, episode),
            ).fetchall()
        finally:
            conn.close()
        return any(self._current(r)["status"] != "failed" for r in rows)

    def list(self) -> list[dict]:
        self._flush_unsaved()
        conn = get_db(self._db_path)
        try:
            rows = conn.execute("SELECT * FROM downloads ORDER BY id").fetchall()
            result = [self._current(r) for r in rows]
        finally:
            conn.close()
        for d in result:
            d["speed"] = self._speeds.get(d["id"])
            # The live figure: the DB copy is written at most once a second.
            if d["id"] in self._progress:
                d["progress"] = self._progress[d["id"]]
        return result

    def cancel(self, dl_id: int) -> None:
        t = self._tasks.get(dl_id)
        if t:
            self._cancel_reasons[dl_id] = "Cancelled"
            t.cancel()
        self._save(dl_id, status="failed", error="Cancelled")
        self._speeds.pop(dl_id, None)
        self._progress.pop(dl_id, None)

    def remove(self, dl_id: int) -> bool:
        t = self._tasks.get(dl_id)
        if t:
            self._cancel_reasons[dl_id] = "Removed"
            t.cancel()
        conn = get_db(self._db_path)
        try:
            row = conn.execute(
                "SELECT file_path FROM downloads WHERE id = ?", (dl_id,)
            ).fetchone()
            if row is None:
                return False
            fp = row["file_path"]
            # File names are per episode now, so another row (a retry that
            # finished) can point at the same file: keep it then.
            shared = fp and conn.execute(
                "SELECT 1 FROM downloads WHERE file_path = ? AND id != ?",
                (fp, dl_id),
            ).fetchone()
            if fp and not shared:
                if t and not t.done():
                    # The task still has the file open: Windows refuses to
                    # delete an open file (WinError 32), which failed the
                    # request ("Failed to fetch") until a second press. Let
                    # the task close it first, then delete it.
                    t.add_done_callback(lambda _t, fp=fp: _unlink_quietly(fp))
                else:
                    _unlink_quietly(fp)
            conn.execute("DELETE FROM downloads WHERE id = ?", (dl_id,))
            conn.commit()
            self._unsaved.pop(dl_id, None)
        finally:
            conn.close()
        self._speeds.pop(dl_id, None)
        self._progress.pop(dl_id, None)
        return True

    def _ids_for(self, title_id: int, episode: int | None,
                 media_type: str | None = None,
                 season: int | None = None) -> list[int]:
        conn = get_db(self._db_path)
        try:
            media_type = resolve_type(conn, title_id, media_type, season, episode)
            if episode is None:
                rows = conn.execute(
                    "SELECT id FROM downloads WHERE title_id = ? AND type = ?",
                    (title_id, media_type),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id FROM downloads WHERE title_id = ? AND type = ? "
                    "AND season IS ? AND episode = ?",
                    (title_id, media_type, season, episode),
                ).fetchall()
            return [r[0] for r in rows]
        finally:
            conn.close()

    def remove_for_title(self, title_id: int, media_type: str | None = None) -> int:
        """Cancel + delete every download for a title. Returns count removed."""
        ids = self._ids_for(title_id, None, media_type)
        for i in ids:
            self.remove(i)
        return len(ids)

    def remove_for_episode(self, title_id: int, episode: int,
                           season: int | None = None) -> int:
        """Cancel + delete one episode's downloads. Returns count removed.

        Matches the season exactly: season=None only removes rows whose season
        is unknown (downloads from before seasons were stored), so deleting
        S2E1 never touches S1E1.
        """
        ids = self._ids_for(title_id, episode, "tv", season)
        for i in ids:
            self.remove(i)
        return len(ids)

    # -- worker --------------------------------------------------------------

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    async def _download(
        self, dl_id: int, file_url: str, size_bytes: int | None, dest: Path,
        resume: bool,
    ) -> None:
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            offset = dest.stat().st_size if (resume and dest.exists()) else 0
            headers = {}
            if offset > 0:
                headers["Range"] = f"bytes={offset}-"
            self._save(dl_id, status="downloading", file_path=str(dest))
            async with self._client.stream("GET", file_url, headers=headers) as resp:
                if resp.status_code == 416 and offset > 0:
                    # Nothing left to send: the file was complete when the
                    # last try ended (stopped just before it was marked
                    # done). Any other size isn't this file: start over next
                    # time instead of failing the same way forever.
                    size = resp.headers.get("content-range", "").rpartition("/")[2]
                    if size == str(offset):
                        self._save(dl_id, status="done", progress=1.0,
                                   completed_at=self._now(), error=None)
                        return
                    dest.unlink(missing_ok=True)
                mode = "wb"
                if resp.status_code == 206 and offset > 0:
                    mode = "ab"
                elif resp.status_code not in (200, 206):
                    # What the server said, for the log (the Failed list only
                    # shows the status). Not the URL: it carries a token.
                    try:
                        said = (await resp.aread())[:300].decode("utf-8", "replace")
                    except Exception:
                        said = ""
                    log.warning("download %d: HTTP %d: %s", dl_id, resp.status_code,
                                said.replace("\n", " ").strip() or "(no body)")
                    resp.raise_for_status()

                total = None
                cr = resp.headers.get("content-range")
                if cr and "/" in cr:
                    total = int(cr.rsplit("/", 1)[1])
                if total is None and size_bytes:
                    total = size_bytes
                if total is None:
                    cl = resp.headers.get("content-length")
                    total = int(cl) if cl else None
                written = offset if mode == "ab" else 0
                if total and not size_bytes:
                    # Only now known how much it is.
                    self._check_space(dest, total,
                                      dest.stat().st_size if dest.exists() else 0, dl_id)

                f = open(dest, mode)
                try:
                    last_speed_time = time.monotonic()
                    last_speed_bytes = 0
                    last_write = time.monotonic()
                    async for chunk in resp.aiter_bytes(CHUNK_BYTES):
                        left = LOOKUP_PAUSE_MAX_S - (time.monotonic() - self._paused_since)
                        if not self._go.is_set() and left > 0:
                            try:
                                await asyncio.wait_for(self._go.wait(), left)
                            except asyncio.TimeoutError:
                                pass
                            # The pause isn't download time: keep the speed honest.
                            last_speed_time = time.monotonic()
                            last_speed_bytes = 0
                        # Off the event loop: a slow disk must not stall the API.
                        await asyncio.to_thread(f.write, chunk)
                        written += len(chunk)
                        last_speed_bytes += len(chunk)
                        now = time.monotonic()
                        if total:
                            self._left[dl_id] = max(0, total - written)
                            self._progress[dl_id] = min(1.0, written / total)
                            if now - last_write >= PROGRESS_WRITE_INTERVAL_S:
                                self._save(dl_id, progress=self._progress[dl_id])
                                last_write = now
                        elapsed = now - last_speed_time
                        if elapsed >= 1.0:
                            self._speeds[dl_id] = last_speed_bytes / elapsed
                            last_speed_time = now
                            last_speed_bytes = 0
                finally:
                    f.close()

            self._save(
                dl_id, status="done", progress=1.0, completed_at=self._now(),
                error=None,
            )
        except asyncio.CancelledError:
            reason = self._cancel_reasons.pop(dl_id, STOPPED_ON_CLOSE)
            if reason != "Removed":
                self._fail(dl_id, reason)
            raise
        except Exception as e:
            if _disk_full(e):
                _make_room(dest)  # first: _fail writes to the database
            self._fail(dl_id, _error_text(e))
        finally:
            self._cancel_reasons.pop(dl_id, None)
            self._speeds.pop(dl_id, None)
            self._progress.pop(dl_id, None)
            self._left.pop(dl_id, None)
            self._tasks.pop(dl_id, None)
