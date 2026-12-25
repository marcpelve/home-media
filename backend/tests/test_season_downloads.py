"""Season downloads (app/season_downloads.py, POST /downloads/season).

The job's two callables are faked: find_sources answers ranked lists, and
resolve answers in the shape of POST /sources/resolve (app/routers/torbox.py:
TorboxClient.resolve's dict plus file_id / download_url / error; its files
come from Torbox's mylist, see tests/test_torbox.py's MYLIST). The downloads
themselves run through a real DownloadManager against a mocked HTTP client.
"""

import asyncio
import sqlite3
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import season_downloads as sd
from app.db import init_db
from app.downloads import DownloadManager
from app.routers import downloads as dl_router
from app.season_downloads import SeasonJobs, Target

TITLE = 4040


@pytest.fixture
def db(tmp_path: Path) -> Path:
    p = tmp_path / "dl.db"
    init_db(p)
    conn = sqlite3.connect(p)
    conn.execute("INSERT INTO titles (tmdb_id, type, title, year) VALUES (?, 'tv', ?, 2024)",
                 (TITLE, "Blue Box"))
    conn.commit()
    conn.close()
    return p


def _rows(db: Path) -> list[dict]:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM downloads ORDER BY id")]
    finally:
        conn.close()


def _resolved(hash_: str, name: str, url: str | None = None, error: str | None = None) -> dict:
    """An answer of POST /sources/resolve."""
    files = [{"file_id": 7, "name": name, "size": 4}] if url else []
    return {"hash": hash_, "cached": bool(url), "torrent_id": 99 if url else None,
            "files": files, "error": error, "download_url": url,
            **({"file_id": 7, "file_name": name} if url else {})}


def _run(db: Path, tmp_path: Path, body, slot_poll_s: float = 0.01, cdn=None):
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        cdn or (lambda r: httpx.Response(200, content=b"body"))))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "downloads", client=client)

    async def go():
        async with mgr:
            jobs = SeasonJobs(mgr, slot_poll_s=slot_poll_s)
            result = await body(mgr, jobs)
            await jobs.wait_all()
            await mgr.wait_all()
            return result, jobs.list()
    try:
        return asyncio.run(go())
    finally:
        asyncio.run(client.aclose())


def test_each_episode_gets_its_top_source(db, tmp_path):
    asked = []

    async def find(s, e):
        asked.append((s, e))
        return [{"hash": f"top{e}"}, {"hash": f"second{e}"}]

    async def resolve(h, s, e):
        return _resolved(h, f"[Group] Blue Box - {e:02d}.mkv", url=f"https://cdn/{h}.mkv")

    async def body(mgr, jobs):
        # An anime: TMDB's S01E26-27 are its Season 2 E1-2.
        return jobs.start(TITLE, "Blue Box", "Season 2",
                          [Target(1, 26, 2, 1), Target(1, 27, 2, 2)], find, resolve)

    started, listed = _run(db, tmp_path, body)
    assert started["status"] == "running" and started["total"] == 2
    assert asked == [(1, 26), (1, 27)], "TMDB numbers go to the source lookup"
    rows = _rows(db)
    assert [(r["season"], r["episode"], r["hash"]) for r in rows] == \
        [(1, 26, "top26"), (1, 27, "top27")]
    assert [(r["display_season"], r["display_episode"]) for r in rows] == [(2, 1), (2, 2)]
    assert Path(rows[0]["file_path"]).name == "Blue Box S02E01.mkv"
    job = listed[0]
    assert (job["status"], job["started"], job["skipped"], job["failed"]) == ("done", 2, 0, [])
    assert job["current"] is None


def test_downloaded_or_downloading_episodes_are_skipped(db, tmp_path):
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO downloads (title_id, type, season, episode, hash, file_path, status, "
        "progress) VALUES (?, 'tv', 1, ?, 'old', ?, ?, 0)",
        [(TITLE, 1, "a.mkv", "done"), (TITLE, 2, "b.mkv", "failed")])
    conn.commit()
    conn.close()
    asked = []

    async def find(s, e):
        asked.append(e)
        return [{"hash": f"h{e}"}]

    async def resolve(h, s, e):
        return _resolved(h, f"Show S01E0{e}.mkv", url=f"https://cdn/{h}.mkv")

    async def body(mgr, jobs):
        return jobs.start(TITLE, "Blue Box", "Season 1",
                          [Target(1, 1), Target(1, 2), Target(1, 3)], find, resolve)

    _, listed = _run(db, tmp_path, body)
    assert asked == [2, 3], "done is skipped; failed is tried again"
    assert (listed[0]["started"], listed[0]["skipped"]) == (2, 1)


def test_a_failing_source_falls_through_to_the_next_ones(db, tmp_path):
    tried = []

    async def find(s, e):
        return [{"hash": f"h{e}-{i}"} for i in range(5)]

    async def resolve(h, s, e):
        tried.append(h)
        if e == 1 and h == "h1-1":  # E1: the second source works
            return _resolved(h, "Show S01E01.mkv", url="https://cdn/e1.mkv")
        if h.endswith("-0"):
            raise httpx.ConnectError("boom")
        return _resolved(h, "", error="This source isn't cached on Torbox. Try a cached source.")

    async def body(mgr, jobs):
        return jobs.start(TITLE, "Blue Box", "Season 1", [Target(1, 1), Target(1, 2)],
                          find, resolve)

    _, listed = _run(db, tmp_path, body)
    assert tried == ["h1-0", "h1-1", "h2-0", "h2-1", "h2-2", "h2-0", "h2-1", "h2-2"], \
        f"at most {sd.MAX_TRIES} sources an episode, and E2 once more at the end"
    assert [r["hash"] for r in _rows(db)] == ["h1-1"]
    job = listed[0]
    assert job["started"] == 1
    assert job["failed"] == [{
        "episode": "S01E02",
        "error": "This source isn't cached on Torbox. Try a cached source. (3 sources tried)",
    }]


def test_no_sources_and_lookup_errors_are_reported_per_episode(db, tmp_path):
    asked = []

    async def find(s, e):
        asked.append(e)
        if e == 1:
            return []
        raise HTTPException(status_code=400, detail="No IMDb ID for this title")

    async def resolve(h, s, e):
        raise AssertionError("nothing to resolve")

    async def body(mgr, jobs):
        return jobs.start(TITLE, "Blue Box", "Season 1", [Target(1, 1), Target(1, 2)],
                          find, resolve)

    _, listed = _run(db, tmp_path, body)
    assert listed[0]["status"] == "done"
    assert listed[0]["failed"] == [
        {"episode": "S01E01", "error": "No sources found."},
        {"episode": "S01E02", "error": "Source lookup failed: No IMDb ID for this title"},
    ]
    assert asked == [1, 2, 1, 2], "each asked again once the downloads are done"


def test_a_failed_lookup_or_download_gets_one_more_try(db, tmp_path):
    """2026-12-09: S03E10's lookup timed out while two downloads ran, and
    S03E01's download got an HTTP 400 a second after its torrent was added.
    Both work when tried again once the downloads are done."""
    lookups = {1: 0, 2: 0}
    statuses = iter([400, 200])

    async def find(s, e):
        lookups[e] += 1
        return [] if e == 2 and lookups[e] == 1 else [{"hash": f"h{e}"}]

    async def resolve(h, s, e):
        return _resolved(h, f"Show S01E0{e}.mkv", url=f"https://cdn/{h}.mkv")

    def cdn(r):
        if r.url.path == "/h1.mkv":
            return httpx.Response(next(statuses), content=b"body")
        return httpx.Response(200, content=b"body")

    async def body(mgr, jobs):
        return jobs.start(TITLE, "Blue Box", "Season 1", [Target(1, 1), Target(1, 2)],
                          find, resolve)

    _, listed = _run(db, tmp_path, body, cdn=cdn)
    assert lookups == {1: 2, 2: 2}
    assert [(r["episode"], r["status"]) for r in _rows(db)] == [(1, "done"), (2, "done")], \
        "the failed row is replaced by the new try"
    job = listed[0]
    assert (job["status"], job["started"], job["failed"]) == ("done", 2, [])


def test_a_download_that_fails_twice_is_reported(db, tmp_path):
    async def find(s, e):
        return [{"hash": "h1"}]

    async def resolve(h, s, e):
        return _resolved(h, "Show S01E01.mkv", url="https://cdn/h1.mkv")

    async def body(mgr, jobs):
        return jobs.start(TITLE, "Blue Box", "Season 1", [Target(1, 1)], find, resolve)

    _, listed = _run(db, tmp_path, body, cdn=lambda r: httpx.Response(400, text="bad link"))
    assert listed[0]["failed"] == [
        {"episode": "S01E01", "error": "The download failed (see Failed below)."}]
    assert [r["status"] for r in _rows(db)] == ["failed"]


async def _until(cond, timeout_s: float = 5.0):
    """Wait for cond() without assuming how fast the loop runs (Windows
    timers are coarse)."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_s
    while not cond():
        assert loop.time() < end, "timed out"
        await asyncio.sleep(0.01)


class _SlotsManager:
    """Only what SeasonJobs uses of DownloadManager, with the number of
    running downloads under the test's control."""

    def __init__(self):
        self.active = sd.MAX_ACTIVE
        self.started = []
        self.have = set()

    def active_count(self):
        return self.active

    def is_active(self, dl_id):
        return False

    def row_state(self, dl_id):
        return {"status": "done", "error": None}

    def has_episode(self, title_id, type_, season, episode):
        return (season, episode) in self.have

    def start(self, hash, url, season=None, episode=None, **kw):
        self.started.append(hash)
        self.have.add((season, episode))
        self.active += 1
        return len(self.started)


def test_waits_for_a_free_download_slot():
    mgr = _SlotsManager()
    asked = []

    async def find(s, e):
        asked.append(e)
        return [{"hash": f"h{e}"}]

    async def resolve(h, s, e):
        return _resolved(h, "x.mkv", url="https://cdn/x.mkv")

    async def go():
        jobs = SeasonJobs(mgr, slot_poll_s=0.01)
        jobs.start(TITLE, "Blue Box", "Season 1", [Target(1, 1), Target(1, 2)], find, resolve)
        await _until(lambda: jobs.list()[0]["current"] is not None)
        assert jobs.list()[0]["current"] == "S01E01: waiting for a download to finish"
        assert asked == [] and mgr.started == [], "both slots taken: nothing resolved yet"
        mgr.active -= 1  # a download finished
        await _until(lambda: mgr.started == ["h1"])
        await _until(lambda: (jobs.list()[0]["current"] or "").startswith("S01E02: waiting"))
        assert mgr.started == ["h1"], "the slot is taken again: E2 waits"
        mgr.active -= 1
        await jobs.wait_all()
        assert mgr.started == ["h1", "h2"]

    asyncio.run(go())


def test_stop_then_dismiss():
    mgr = _SlotsManager()  # every slot taken, so the job waits

    async def find(s, e):
        return []

    async def go():
        jobs = SeasonJobs(mgr, slot_poll_s=0.01)
        job = jobs.start(TITLE, "Blue Box", "Season 1", [Target(1, 1)], find, find)
        await _until(lambda: jobs.list()[0]["current"] is not None)
        assert jobs.running() == 1
        assert jobs.remove(job["id"]) is True
        await jobs.wait_all()
        assert jobs.list()[0]["status"] == "stopped" and jobs.running() == 0
        assert jobs.remove(job["id"]) is True, "a finished job is dismissed"
        assert jobs.list() == []
        assert jobs.remove(job["id"]) is False

    asyncio.run(go())


def test_route_starts_lists_and_stops(db, tmp_path, monkeypatch):
    seen = {}

    async def fake_get_sources(tmdb_id, query, request):
        seen["sources"] = (tmdb_id, query.season, query.episode, query.media_type)
        return {"sources": [{"hash": "abc"}], "count": 1}

    async def fake_resolve(req, request):
        seen["resolve"] = (req.hash, req.season, req.episode, req.title_id, req.type)
        return _resolved(req.hash, "Blue Box S01E01.mkv", url="https://cdn/abc.mkv")

    monkeypatch.setattr(dl_router, "get_sources", fake_get_sources)
    monkeypatch.setattr(dl_router, "resolve", fake_resolve)
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=b"body")))
    app = FastAPI()
    app.state.downloads = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)
    app.state.season_jobs = SeasonJobs(app.state.downloads, slot_poll_s=0.02)
    app.include_router(dl_router.router)
    with TestClient(app) as tc:
        assert tc.post("/downloads/season", json={"title_id": TITLE, "episodes": []}
                       ).status_code == 400
        r = tc.post("/downloads/season", json={
            "title_id": TITLE, "title": "Blue Box", "label": "Season 1",
            "episodes": [{"season": 1, "episode": 1}]})
        assert r.status_code == 200
        job_id = r.json()["id"]
        for _ in range(250):
            listed = tc.get("/downloads").json()
            if listed["seasons"] and listed["seasons"][0]["status"] == "done":
                break
            time.sleep(0.02)
        assert listed["seasons"][0]["started"] == 1
        assert [d["hash"] for d in listed["downloads"]] == ["abc"]
        assert seen == {"sources": (TITLE, 1, 1, "tv"),
                        "resolve": ("abc", 1, 1, TITLE, "tv")}
        assert tc.delete(f"/downloads/season/{job_id}").status_code == 200
        assert tc.get("/downloads").json()["seasons"] == []
        assert tc.delete(f"/downloads/season/{job_id}").status_code == 404
    asyncio.run(client.aclose())


class _SlowBody(httpx.AsyncByteStream):
    """A download body that trickles until the test lets it finish."""

    def __init__(self, release: asyncio.Event):
        self.release = release

    async def __aiter__(self):
        yield b"part"
        await self.release.wait()
        yield b"rest"


@pytest.mark.parametrize("how", ["cancel", "remove"])
def test_a_download_you_stop_is_not_retried(db, tmp_path, how):
    """Review 2026-12-09 §1: the retry pass used to start an episode again
    after you cancelled or removed its download."""
    release = asyncio.Event()
    lookups = []

    async def find(s, e):
        lookups.append(e)
        return [{"hash": f"h{e}"}]

    async def resolve(h, s, e):
        res = _resolved(h, f"Show S01E0{e}.mkv", url=f"https://cdn/{h}.mkv")
        res["files"][0]["size"] = 8  # "part" + "rest": E1 isn't done after "part"
        return res

    def cdn(r):
        if r.url.path == "/h1.mkv":
            return httpx.Response(200, stream=_SlowBody(release))
        return httpx.Response(200, content=b"body")

    async def body(mgr, jobs):
        jobs.start(TITLE, "Blue Box", "Season 1", [Target(1, 1), Target(1, 2)], find, resolve)
        loop = asyncio.get_running_loop()
        end = loop.time() + 5
        while True:
            e1 = next((r["id"] for r in _rows(db) if r["episode"] == 1), None)
            if e1 is not None and mgr.is_active(e1):
                break
            assert loop.time() < end, ("E1 never started", [(r["episode"], r["status"], r["error"]) for r in _rows(db)])
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)  # into its body, which waits on release
        if how == "cancel":
            mgr.cancel(e1)
        else:
            mgr.remove(e1)
        release.set()

    _, listed = _run(db, tmp_path, body, cdn=cdn)
    assert lookups == [1, 2], "E1 isn't looked up again"
    rows = {r["episode"]: r["status"] for r in _rows(db)}
    assert rows == ({1: "failed", 2: "done"} if how == "cancel" else {2: "done"})
    job = listed[0]
    assert (job["status"], job["failed"]) == ("done", []), "and isn't reported as failed"


def test_cached_sources_are_tried_first(db, tmp_path):
    """Only those can be downloaded; three uncached ones on top used to use
    up the episode's tries."""
    tried = []

    async def find(s, e):
        return [{"hash": f"h{i}", "cached": i >= 3} for i in range(5)]

    async def resolve(h, s, e):
        tried.append(h)
        return _resolved(h, "Show S01E01.mkv", url="https://cdn/e1.mkv" if h == "h4" else "")

    async def body(mgr, jobs):
        return jobs.start(TITLE, "Blue Box", "Season 1", [Target(1, 1)], find, resolve)

    _, listed = _run(db, tmp_path, body)
    assert tried == ["h3", "h4"] and listed[0]["started"] == 1


def test_no_room_ends_the_job_instead_of_looking_up_every_episode(db, tmp_path, monkeypatch):
    GB = 1024 ** 3
    monkeypatch.setattr("app.downloads.shutil.disk_usage",
                        lambda p: type("Usage", (), {"free": 5 * GB})())
    asked = []

    async def find(s, e):
        asked.append(e)
        return [{"hash": "big"}, {"hash": "small"}] if e == 1 else [{"hash": "big"}]

    async def resolve(h, s, e):
        res = _resolved(h, f"Show S01E0{e}.mkv", url=f"https://cdn/{h}{e}.mkv")
        res["files"][0]["size"] = 4 * GB if h == "big" else 4
        return res

    async def body(mgr, jobs):
        return jobs.start(TITLE, "Blue Box", "Season 1", [Target(1, n) for n in (1, 2, 3)],
                          find, resolve)

    _, listed = _run(db, tmp_path, body)
    assert asked == [1, 2], "E1's second source fits; E2 has none that does"
    assert [(r["episode"], r["hash"]) for r in _rows(db)] == [(1, "small")]
    job = listed[0]
    assert (job["status"], job["started"], job["current"]) == ("done", 1, None)
    assert [f["episode"] for f in job["failed"]] == ["S01E02", "S01E03"]
    assert "This needs 4.0 GB plus 2.0 GB to spare" in job["failed"][0]["error"]
    assert job["failed"][1]["error"] == "Not started: not enough disk space."


def test_the_route_says_why_a_download_was_refused(db, tmp_path, monkeypatch):
    monkeypatch.setattr("app.downloads.shutil.disk_usage",
                        lambda p: type("Usage", (), {"free": 1024 ** 3})())
    app = FastAPI()
    app.state.downloads = DownloadManager(db_path=db, dest_dir=tmp_path / "d")
    app.include_router(dl_router.router)
    with TestClient(app) as tc:
        ask = {"hash": "h", "file_url": "https://cdn/x.mkv", "title_id": TITLE, "type": "tv",
               "season": 1, "episode": 1, "size_bytes": 5 * 1024 ** 3, "filename": "x.mkv"}
        r = tc.post("/downloads", json=ask)
        assert r.status_code == 507 and "Not enough disk space" in r.json()["detail"]
        r = tc.post("/downloads", json={**ask, "filename": "x.mkv.exe"})
        assert r.status_code == 400 and "isn't a video" in r.json()["detail"]
    assert _rows(db) == []
