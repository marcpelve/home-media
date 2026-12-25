"""Download a whole season, the top source of each episode (v0.4.0).

POST /downloads/season starts a job; the job finds each episode's sources the
way one-click Download does (POST /sources/{id}, then /sources/resolve on the
top source) and hands the file to the DownloadManager. It runs in the
backend, so it carries on while the app shows other pages.

- Episodes already downloaded, or downloading, are skipped (so running it
  again after a stop picks up where it left off).
- At most MAX_ACTIVE downloads run at once (all downloads, not just this
  job's): the job waits for a free slot before it resolves the next episode,
  so its download link is fresh and the bandwidth isn't split twelve ways.
- An episode whose top source fails (not cached, a pack without the episode,
  no link) tries the next one, up to MAX_TRIES: nobody is there to pick from
  a list.
- When the disk has no room for any of an episode's sources, the job stops
  there: every other episode would need a lookup only to fail the same way.
- Once its downloads are done, the job tries once more every episode that
  isn't there: a lookup that came back empty, or a download that failed.
  It is "running" until then. A download you cancelled or removed is left
  alone.
- Jobs live in memory. Quitting stops a job; the downloads it started are
  like any others (reset_interrupted marks them failed, and the next run
  resumes them).

The job only knows two callables, so tests fake them:
  find_sources(season, episode) -> ranked list of sources (dicts with "hash")
  resolve(hash, season, episode) -> /sources/resolve's answer
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

from fastapi import HTTPException

from app.downloads import DownloadManager, DownloadRefused, NoSpace

log = logging.getLogger("app.downloads")

MAX_ACTIVE = 2
MAX_TRIES = 3
SLOT_POLL_S = 2.0

FindSources = Callable[[int, int], Awaitable[list[dict]]]
Resolve = Callable[[str, int, int], Awaitable[dict]]


@dataclass
class Target:
    """One episode: TMDB's numbers (what everything keys on) and, for an
    anime with a season layout, the numbers shown (file name and label)."""
    season: int
    episode: int
    display_season: int | None = None
    display_episode: int | None = None

    @property
    def label(self) -> str:
        s = self.display_season if self.display_season is not None else self.season
        e = self.display_episode if self.display_episode is not None else self.episode
        return f"S{s:02d}E{e:02d}"


def _reason(exc: BaseException) -> str:
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


class _DiskFull(Exception):
    """No room for this episode: the job ends. The message says how much."""


class SeasonJobs:
    """The running and finished season jobs. A finished job stays listed
    (with its failures) until it is dismissed."""

    def __init__(self, manager: DownloadManager, slot_poll_s: float = SLOT_POLL_S) -> None:
        self._mgr = manager
        self._slot_poll_s = slot_poll_s
        self._jobs: dict[int, dict] = {}
        self._tasks: dict[int, asyncio.Task] = {}
        self._ids = itertools.count(1)

    def start(self, title_id: int, title: str, label: str, targets: list[Target],
              find_sources: FindSources, resolve: Resolve) -> dict:
        job_id = next(self._ids)
        job = {
            "id": job_id,
            "title_id": title_id,
            "title": title,
            "label": label,
            "total": len(targets),
            "started": 0,   # handed to the download manager
            "skipped": 0,   # already downloaded or downloading
            "failed": [],   # [{"episode": "S01E03", "error": "..."}]
            "current": None,  # what it is doing now, for the Downloads page
            "status": "running",  # running | done | stopped
        }
        self._jobs[job_id] = job
        self._tasks[job_id] = asyncio.create_task(
            self._run(job, targets, find_sources, resolve))
        log.info("season download %d: tv %s %s, %d episodes", job_id, title_id,
                 label, len(targets))
        return dict(job)

    def list(self) -> list[dict]:
        return [{**j, "failed": list(j["failed"])} for j in self._jobs.values()]

    def running(self) -> int:
        return sum(1 for j in self._jobs.values() if j["status"] == "running")

    def remove(self, job_id: int) -> bool:
        """Stop a running job (the downloads it started carry on), or dismiss
        a finished one."""
        job = self._jobs.get(job_id)
        if job is None:
            return False
        task = self._tasks.get(job_id)
        if job["status"] == "running" and task is not None:
            task.cancel()
            job["status"] = "stopped"
            job["current"] = None
        else:
            del self._jobs[job_id]
        return True

    async def wait_all(self) -> None:
        """Await every job (tests)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    async def close(self) -> None:
        tasks = list(self._tasks.values())
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def __aenter__(self) -> "SeasonJobs":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    # -- the job ---------------------------------------------------------------

    async def _wait_for_slot(self, job: dict, t: Target) -> None:
        while self._mgr.active_count() >= MAX_ACTIVE:
            job["current"] = f"{t.label}: waiting for a download to finish"
            await asyncio.sleep(self._slot_poll_s)

    async def _attempt(self, job: dict, t: Target, find_sources: FindSources,
                       resolve: Resolve, dl_ids: list[int]) -> str | None:
        """Find and start one episode: None when it started, else why not.
        Raises _DiskFull when only the disk stood in the way."""
        job["current"] = f"{t.label}: finding sources"
        try:
            sources = await find_sources(t.season, t.episode)
        except Exception as e:
            return "Source lookup failed: " + _reason(e)
        if not sources:
            return "No sources found."
        errors: list[str] = []
        no_space: NoSpace | None = None
        # Cached on Torbox first (best first within each): only those can be
        # downloaded. Unknown for all when Torbox couldn't be asked.
        sources = sorted(sources, key=lambda s: not s.get("cached"))
        for src in sources[:MAX_TRIES]:
            job["current"] = f"{t.label}: getting the file"
            try:
                res = await resolve(src["hash"], t.season, t.episode)
            except Exception as e:
                errors.append(_reason(e))
                continue
            url = res.get("download_url")
            if not url:
                errors.append(res.get("error") or "No download link for this source.")
                continue
            files = res.get("files") or []
            target = next((f for f in files if f.get("file_id") == res.get("file_id")),
                          files[0] if files else {})
            try:
                dl_ids.append(self._mgr.start(
                    src["hash"], url, title_id=job["title_id"], episode=t.episode,
                    season=t.season, size_bytes=target.get("size"),
                    filename=target.get("name"), media_type="tv",
                    display_season=t.display_season, display_episode=t.display_episode,
                ))
            except NoSpace as e:
                no_space = no_space or e  # the next source can be smaller
                continue
            except DownloadRefused as e:
                errors.append(str(e))
                continue
            return None
        if no_space is not None:
            raise _DiskFull(str(no_space))
        tried = min(MAX_TRIES, len(sources))
        return (errors[-1] if errors else "No download link.") + \
            (f" ({tried} sources tried)" if tried > 1 else "")

    async def _wait_for_downloads(self, job: dict, dl_ids: list[int]) -> None:
        while True:
            left = sum(1 for i in dl_ids if self._mgr.is_active(i))
            if not left:
                return
            job["current"] = (f"Waiting for {left} download{'s' if left > 1 else ''} "
                              "to finish")
            await asyncio.sleep(self._slot_poll_s)

    async def _run(self, job: dict, targets: list[Target],
                   find_sources: FindSources, resolve: Resolve) -> None:
        title_id = job["title_id"]
        failed: dict[str, str] = {}  # label -> why, the latest try's
        started: set[str] = set()
        skipped: set[str] = set()
        dl_ids: list[int] = []
        ep_dl: dict[str, int] = {}  # label -> the download this job started

        def have(t: Target) -> bool:
            return self._mgr.has_episode(title_id, "tv", t.season, t.episode)

        def dropped(t: Target) -> bool:
            """You cancelled or removed this job's download of it (review
            2026-12-09 §1): the retry pass leaves it alone. A removed row is
            gone; Clear all removes failed rows too, which also counts."""
            dl_id = ep_dl.get(t.label)
            if dl_id is None:
                return False
            row = self._mgr.row_state(dl_id)
            return row is None or (row["status"] == "failed"
                                   and row["error"] in ("Cancelled", "Removed"))

        def publish() -> None:
            job["started"] = len(started)
            job["skipped"] = len(skipped)
            job["failed"] = [{"episode": t.label, "error": failed[t.label]}
                             for t in targets if t.label in failed]

        async def one(t: Target) -> None:
            await self._wait_for_slot(job, t)
            if have(t):  # started by hand while this one waited
                failed.pop(t.label, None)
                return
            before = len(dl_ids)
            try:
                err = await self._attempt(job, t, find_sources, resolve, dl_ids)
            except _DiskFull as e:
                failed[t.label] = str(e)
                raise
            if len(dl_ids) > before:
                ep_dl[t.label] = dl_ids[-1]
            if err is None:
                started.add(t.label)
                failed.pop(t.label, None)
            else:
                failed[t.label] = err
                log.info("season download %d: %s failed: %s", job["id"], t.label, err)
            publish()

        async def all_of_them() -> None:
            for t in targets:
                if have(t):
                    skipped.add(t.label)
                    publish()
                    continue
                await one(t)
            # One more try for what isn't there once this job's downloads
            # are done: a lookup that failed (on 2026-12-09 every provider
            # timed out while two downloads took the bandwidth) or a download
            # that failed (an HTTP 400 for a torrent added a second before).
            await self._wait_for_downloads(job, dl_ids)
            retry = [t for t in targets
                     if t.label not in skipped and not have(t) and not dropped(t)]
            if retry:
                log.info("season download %d: trying %d episode(s) again", job["id"],
                         len(retry))
            for t in retry:
                await one(t)

        try:
            try:
                await all_of_them()
            except _DiskFull as e:
                log.warning("season download %d: stopping: %s", job["id"], e)
                for t in targets:
                    if t.label not in started and t.label not in failed and have(t):
                        skipped.add(t.label)
                    elif t.label not in started and t.label not in failed:
                        failed[t.label] = "Not started: not enough disk space."
                publish()
            await self._wait_for_downloads(job, dl_ids)
            for t in targets:
                if (t.label not in skipped and t.label not in failed and not have(t)
                        and not dropped(t)):
                    failed[t.label] = "The download failed (see Failed below)."
            publish()
            job["status"] = "done"
        except asyncio.CancelledError:
            job["status"] = "stopped"
            raise
        finally:
            job["current"] = None
            self._tasks.pop(job["id"], None)
            log.info("season download %d %s: %d started, %d skipped, %d failed",
                     job["id"], job["status"], job["started"], job["skipped"],
                     len(job["failed"]))
