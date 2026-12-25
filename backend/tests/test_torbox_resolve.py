"""Torbox resolve for torrents not yet in the account, error reasons, and
file picking (httpx.MockTransport, no real API calls)."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import init_db
from app.routers.torbox import router as torbox_router
from app.torbox import TorboxClient, pick_file

KEY = "test_torbox_key"
HASH = "aabbccddeeff00112233445566778899aabbccdd"
DL = "https://cdn.example.com/file.mkv?token=secret"

PACK_FILES = [
    {"id": 0, "name": "The.Rookie.S08.1080p/The.Rookie.S08E08.1080p.mkv", "size": 900},
    {"id": 1, "name": "The.Rookie.S08.1080p/The.Rookie.S08E09.1080p.mkv", "size": 800},
    {"id": 2, "name": "The.Rookie.S08.1080p/Sample/the.rookie.s08e09.sample.mkv", "size": 50},
    {"id": 3, "name": "The.Rookie.S08.1080p/The.Rookie.S08E10.1080p.mkv", "size": 950},
    {"id": 4, "name": "The.Rookie.S08.1080p/RARBG.txt", "size": 1},
]


def err(status: int, code: str, detail: str) -> httpx.Response:
    return httpx.Response(status, json={"success": False, "error": code,
                                        "detail": detail, "data": None})


def ok(data) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": data})


class FakeTorbox:
    """A small stateful Torbox: a torrent added via createtorrent shows up in
    mylist only with bypass_cache, and lists its files after `ready_after`
    by-id polls."""

    def __init__(self, cached=True, in_account=False, files=None, ready_after=1,
                 create_resp=None, dl_resp=None, return_torrent_id=True):
        self.cached = cached
        self.files = files if files is not None else PACK_FILES
        self.ready_after = ready_after
        self.create_resp = create_resp
        self.dl_resp = dl_resp
        self.return_torrent_id = return_torrent_id
        self.added = in_account
        self.polls = 0
        self.calls: list[httpx.Request] = []

    def torrent(self, with_files: bool) -> dict:
        return {"id": 777, "hash": HASH.upper(), "name": "The.Rookie.S08",
                "files": list(self.files) if with_files else []}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path, q = request.url.path, request.url.params
        if path.endswith("/checkcached"):
            return ok({HASH: {"hash": HASH}} if self.cached else {})
        if path.endswith("/createtorrent"):
            if self.create_resp is not None:
                return self.create_resp
            self.added = True
            data = {"hash": HASH, "name": "The.Rookie.S08"}
            if self.return_torrent_id:
                data["torrent_id"] = 777
            return ok(data)
        if path.endswith("/mylist"):
            fresh = q.get("bypass_cache") == "true"
            if "id" in q:
                if not self.added:
                    return err(404, "NOT_FOUND", "no such torrent")
                self.polls += 1
                return ok(self.torrent(self.polls >= self.ready_after))
            # The plain (cached) list never shows a just-added torrent.
            if self.added and fresh:
                self.polls += 1
                return ok([self.torrent(self.polls >= self.ready_after)])
            return ok([])
        if path.endswith("/requestdl"):
            return self.dl_resp if self.dl_resp is not None else ok(DL)
        return httpx.Response(404)


def make_client(tmp_path: Path, fake: FakeTorbox):
    db_path = tmp_path / "tb.db"
    init_db(db_path)
    http = httpx.AsyncClient(base_url="https://api.torbox.app",
                             transport=httpx.MockTransport(fake))
    client = TorboxClient(api_key=KEY, db_path=db_path, client=http)

    async def no_sleep(_s):
        return None

    client._sleep = no_sleep
    return client, http, db_path


def run_resolve(tmp_path, fake):
    client, http, db_path = make_client(tmp_path, fake)
    try:
        return asyncio.run(client.resolve(HASH)), db_path
    finally:
        asyncio.run(http.aclose())


def debrid_row(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute("SELECT cached, torbox_added FROM debrid_state WHERE hash=?",
                            (HASH,)).fetchone()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# resolve()
# ---------------------------------------------------------------------------

def test_new_torrent_is_added_and_polled_by_id(tmp_path):
    fake = FakeTorbox(ready_after=3)
    result, db_path = run_resolve(tmp_path, fake)
    assert result["error"] is None
    assert result["torrent_id"] == 777
    assert [f["file_id"] for f in result["files"]] == [0, 1, 2, 3, 4]
    creates = [c for c in fake.calls if c.url.path.endswith("/createtorrent")]
    assert len(creates) == 1
    assert b"magnet%3A%3Fxt%3Durn%3Abtih%3A" + HASH.encode() in creates[0].content
    by_id = [c for c in fake.calls
             if c.url.path.endswith("/mylist") and "id" in c.url.params]
    assert by_id and all(c.url.params["bypass_cache"] == "true" for c in by_id)
    assert by_id[0].url.params["id"] == "777"
    assert debrid_row(db_path) == (1, 1)


def test_existing_torrent_found_with_bypass_cache(tmp_path):
    fake = FakeTorbox(in_account=True)
    result, db_path = run_resolve(tmp_path, fake)
    assert result["torrent_id"] == 777 and result["files"]
    assert not any(c.url.path.endswith("/createtorrent") for c in fake.calls)
    first_list = next(c for c in fake.calls if c.url.path.endswith("/mylist"))
    assert first_list.url.params["bypass_cache"] == "true"
    assert debrid_row(db_path) == (1, 1)


def test_falls_back_to_hash_search_without_torrent_id(tmp_path):
    fake = FakeTorbox(return_torrent_id=False, ready_after=2)
    result, _ = run_resolve(tmp_path, fake)
    assert result["error"] is None
    assert result["torrent_id"] == 777 and result["files"]


def test_not_ready_in_time_gives_reason(tmp_path):
    fake = FakeTorbox(ready_after=10_000)
    result, db_path = run_resolve(tmp_path, fake)
    assert result["files"] == []
    assert "still preparing" in result["error"]
    assert result["torrent_id"] == 777
    assert debrid_row(db_path) == (1, 0)


def test_not_cached_gives_reason(tmp_path):
    fake = FakeTorbox(cached=False)
    result, _ = run_resolve(tmp_path, fake)
    assert result["cached"] is False
    assert "isn't cached" in result["error"]
    assert not any(c.url.path.endswith("/createtorrent") for c in fake.calls)


@pytest.mark.parametrize("code,status,needle", [
    ("ACTIVE_LIMIT", 429, "active downloads"),
    ("MONTHLY_LIMIT", 429, "monthly"),
    ("DOWNLOAD_TOO_LARGE", 400, "larger than your plan"),
    ("BAD_TOKEN", 401, "API key"),
    ("SOMETHING_NEW", 500, "SOMETHING_NEW"),
])
def test_createtorrent_errors_become_reasons(tmp_path, caplog, code, status, needle):
    fake = FakeTorbox(create_resp=err(status, code, "detail text"))
    with caplog.at_level(logging.WARNING, logger="app.torbox"):
        result, _ = run_resolve(tmp_path, fake)
    assert needle in result["error"]
    assert result["files"] == []
    assert any("createtorrent" in r.getMessage() for r in caplog.records)
    assert KEY not in caplog.text


def test_success_false_with_200_is_an_error(tmp_path):
    resp = httpx.Response(200, json={"success": False, "error": "ACTIVE_LIMIT",
                                     "detail": "too many", "data": None})
    result, _ = run_resolve(tmp_path, FakeTorbox(create_resp=resp))
    assert "active downloads" in result["error"]


def test_validation_error_shape(tmp_path):
    resp = httpx.Response(422, json={"detail": [{"loc": ["body", "magnet"],
                                                 "msg": "field required"}]})
    result, _ = run_resolve(tmp_path, FakeTorbox(create_resp=resp))
    assert "422" in result["error"] and "field required" in result["error"]



class Unreachable(FakeTorbox):
    """FakeTorbox whose calls to one endpoint fail at the network level."""

    def __init__(self, failing: str, exc=httpx.ConnectError, **kw):
        super().__init__(**kw)
        self.failing = failing
        self.exc = exc

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(self.failing):
            self.calls.append(request)
            raise self.exc("boom", request=request)
        return super().__call__(request)


@pytest.mark.parametrize("failing,exc", [
    ("/checkcached", httpx.ConnectError),
    ("/checkcached", httpx.ReadTimeout),
    ("/mylist", httpx.ConnectError),
    ("/createtorrent", httpx.ConnectError),
])
def test_network_failures_become_reasons(tmp_path, caplog, failing, exc):
    fake = Unreachable(failing, exc)
    with caplog.at_level(logging.WARNING, logger="app.torbox"):
        result, _ = run_resolve(tmp_path, fake)
    assert result["files"] == []
    assert "Couldn't reach Torbox" in result["error"]
    assert exc.__name__ in caplog.text
    assert KEY not in caplog.text


def test_network_failure_while_polling_new_torrent(tmp_path):
    class PollFails(FakeTorbox):
        def __call__(self, request):
            if request.url.path.endswith("/mylist") and self.added:
                raise httpx.ConnectError("boom", request=request)
            return super().__call__(request)

    result, _ = run_resolve(tmp_path, PollFails())
    assert result["files"] == []
    assert "still preparing" in result["error"]


@pytest.mark.parametrize("appears", [True, False])
def test_a_new_torrent_not_listed_yet_is_a_normal_wait(tmp_path, caplog, appears):
    """Torbox answers 404 ITEM_NOT_FOUND for a moment after adding: one INFO
    line, and a warning only when the files never come."""
    class SlowToList(FakeTorbox):
        asked = 0

        def __call__(self, request):
            if request.url.path.endswith("/mylist") and "id" in request.url.params:
                self.asked += 1
                if not appears or self.asked <= 4:
                    return err(404, "ITEM_NOT_FOUND", "Torrent not found")
            return super().__call__(request)

    with caplog.at_level(logging.INFO, logger="app.torbox"):
        result, _ = run_resolve(tmp_path, SlowToList())
    assert bool(result["files"]) == appears
    said = [r for r in caplog.records if "not in Torbox's list yet" in r.getMessage()]
    assert [r.levelname for r in said] == ["INFO"]
    warned = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warned) == (0 if appears else 1) and all("not ready after" in w for w in warned)


# ---------------------------------------------------------------------------
# /sources/resolve
# ---------------------------------------------------------------------------

def make_app(tmp_path, fake):
    client, http, _ = make_client(tmp_path, fake)
    app = FastAPI()
    app.state.torbox_client = client
    app.include_router(torbox_router)
    return app, http


def test_endpoint_picks_episode_from_pack(tmp_path):
    fake = FakeTorbox()
    app, http = make_app(tmp_path, fake)
    with TestClient(app) as tc:
        body = tc.post("/sources/resolve",
                       json={"hash": HASH, "season": 8, "episode": 9}).json()
    asyncio.run(http.aclose())
    assert body["file_id"] == 1
    assert body["download_url"] == DL
    assert body["error"] is None
    dl = next(c for c in fake.calls if c.url.path.endswith("/requestdl"))
    assert dl.url.params["file_id"] == "1"
    assert dl.url.params["torrent_id"] == "777"


def test_endpoint_explicit_file_id_wins(tmp_path):
    fake = FakeTorbox()
    app, http = make_app(tmp_path, fake)
    with TestClient(app) as tc:
        body = tc.post("/sources/resolve",
                       json={"hash": HASH, "file_id": 3, "season": 8, "episode": 9}).json()
    asyncio.run(http.aclose())
    assert body["file_id"] == 3


def test_endpoint_requestdl_error_reason(tmp_path, caplog):
    fake = FakeTorbox(dl_resp=err(401, "BAD_TOKEN", "bad token"))
    app, http = make_app(tmp_path, fake)
    with caplog.at_level(logging.WARNING, logger="app.torbox"):
        with TestClient(app) as tc:
            body = tc.post("/sources/resolve", json={"hash": HASH}).json()
    asyncio.run(http.aclose())
    assert body["download_url"] is None
    assert "API key" in body["error"]
    assert "token=" not in caplog.text and KEY not in caplog.text


def test_endpoint_failure_has_error_and_no_url(tmp_path):
    fake = FakeTorbox(create_resp=err(429, "ACTIVE_LIMIT", "x"))
    app, http = make_app(tmp_path, fake)
    with TestClient(app) as tc:
        body = tc.post("/sources/resolve", json={"hash": HASH}).json()
    asyncio.run(http.aclose())
    assert body["download_url"] is None
    assert "active downloads" in body["error"]



def test_endpoint_network_failure_is_a_reason_not_a_500(tmp_path):
    app, http = make_app(tmp_path, Unreachable("/checkcached"))
    with TestClient(app) as tc:
        resp = tc.post("/sources/resolve", json={"hash": HASH, "season": 8, "episode": 9})
    asyncio.run(http.aclose())
    assert resp.status_code == 200
    body = resp.json()
    assert body["download_url"] is None
    assert "Couldn't reach Torbox" in body["error"]


# ---------------------------------------------------------------------------
# pick_file
# ---------------------------------------------------------------------------

def f(i, name, size):
    return {"file_id": i, "name": name, "size": size}


def test_pick_episode_skips_sample():
    files = [f(1, "pack/show.s08e09.sample.mkv", 10), f(2, "pack/Show.S08E09.mkv", 5),
             f(3, "pack/Show.S08E10.mkv", 50)]
    assert pick_file(files, 8, 9)["file_id"] == 2


@pytest.mark.parametrize("name", ["Show 8x09 Title.mp4", "show.s8e9.mkv",
                                  "Show - S08 E09.avi", "Show_S8E09_720p.m4v"])
def test_pick_episode_formats(name):
    files = [f(1, "Show.S08E01.mkv", 999), f(2, name, 5)]
    assert pick_file(files, 8, 9)["file_id"] == 2


def test_pick_does_not_match_longer_numbers():
    files = [f(1, "Show.S08E091.mkv", 999), f(2, "Show.S08E19.mkv", 998),
             f(3, "Show.S18E09.mkv", 997), f(4, "Show.S08E09.mkv", 1)]
    assert pick_file(files, 8, 9)["file_id"] == 4


def test_pick_ignores_folder_name():
    files = [f(1, "Show.S08E09.Pack/Show.S08E01.mkv", 999),
             f(2, "Show.S08E09.Pack/Show.S08E02.mkv", 5)]
    # No file matches E09 by its own name: none, not the largest (v0.4.5).
    assert pick_file(files, 8, 9) is None
    assert pick_file(files, 8, 2)["file_id"] == 2


def test_pick_largest_video_for_movie():
    files = [f(1, "Movie/Sample.mkv", 900), f(2, "Movie/Movie.2024.mkv", 800),
             f(3, "Movie/extras.nfo", 10_000), f(4, "Movie/Movie.Trailer.mp4", 850)]
    assert pick_file(files)["file_id"] == 2


@pytest.mark.parametrize("name", ["a.rar", "Some.Movie.2024.2160p.mkv.exe", "Movie.mkv.lnk", ""])
def test_nothing_is_picked_when_nothing_is_a_video(name):
    for se in ((), (1, 1)):
        assert pick_file([f(7, name, 900), f(8, "readme.txt", 1)], *se) is None
    assert pick_file([]) is None


def test_a_title_with_trailer_in_its_name_still_plays():
    files = [f(1, "Trailer.Park.Boys.S01E01.mkv", 9), f(2, "Trailer.Park.Boys.S01E02.mkv", 5)]
    assert pick_file(files, 1, 2)["file_id"] == 2
    assert pick_file(files[:1], 1, 1)["file_id"] == 1


@pytest.mark.parametrize("ask", [{}, {"season": 8, "episode": 9}, {"file_id": 1}])
def test_endpoint_a_torrent_without_a_video(tmp_path, ask):
    fake = FakeTorbox()
    app, http = make_app(tmp_path, fake)

    async def resolved(hash):
        return {"hash": hash, "cached": True, "torrent_id": 777, "error": None,
                "files": [f(1, "Some.Movie.2160p/Some.Movie.2160p.mkv.exe", 900),
                          f(2, "Some.Movie.2160p/info.nfo", 1)]}

    app.state.torbox_client.resolve = resolved
    with TestClient(app) as tc:
        body = tc.post("/sources/resolve", json={"hash": HASH, **ask}).json()
    asyncio.run(http.aclose())
    assert body["download_url"] is None and "file_id" not in body
    assert body["error"] == "There's no video file in this torrent. Try another source."
    assert not [c for c in fake.calls if c.url.path.endswith("/requestdl")]
