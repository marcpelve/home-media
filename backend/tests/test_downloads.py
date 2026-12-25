"""DownloadManager: dedupe, seasons, file naming, resume, progress writes,
failure reasons, the startup reset, and the downloads season migration.

Exercises the DB-direct + background-task code path with a mocked HTTP client
(no network, no real debrid).
"""

import asyncio
import errno
import sqlite3
from pathlib import Path

import httpx
import pytest

from app import downloads as dl_mod
from app.db import init_db
from app.downloads import DownloadManager, _error_text
from app.library import build_library, local_file_for


def _seed_title(db_path: Path, tmdb_id: int = 1, type_: str = "tv",
                title: str = "T", year: int | None = 2020) -> None:
    """Insert a title row so names and the downloads FK have a parent."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO titles (tmdb_id, type, title, year) VALUES (?, ?, ?, ?)",
        (tmdb_id, type_, title, year),
    )
    conn.commit()
    conn.close()


def _rows(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM downloads ORDER BY id")]
    finally:
        conn.close()


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _run(mgr: DownloadManager, client: httpx.AsyncClient, body):
    async def go():
        async with mgr:
            result = body(mgr)
            if asyncio.iscoroutine(result):
                result = await result
            await mgr.wait_all()
            return result
    try:
        return asyncio.run(go())
    finally:
        asyncio.run(client.aclose())


@pytest.fixture
def db(tmp_path: Path) -> Path:
    p = tmp_path / "dl.db"
    init_db(p)
    return p


# -- dedupe and removal -----------------------------------------------------

def test_download_start_dedupes_in_progress(db: Path, tmp_path: Path):
    _seed_title(db)
    client = _client(lambda r: httpx.Response(200, content=b"body"))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "downloads", client=client)

    def body(m):
        # No await between starts, so the first row is still 'queued'.
        id1 = m.start("h1", "https://cdn/a.mkv", title_id=1, season=1, episode=1,
                      size_bytes=4, filename="a.mkv")
        id2 = m.start("h1", "https://cdn/a.mkv", title_id=1, season=1, episode=1,
                      size_bytes=4, filename="a.mkv")
        id3 = m.start("h2", "https://cdn/b.mkv", title_id=1, season=1, episode=2,
                      size_bytes=4, filename="b.mkv")
        return id1, id2, id3

    id1, id2, id3 = _run(mgr, client, body)
    assert id1 == id2, "an in-progress download for the same episode is deduped"
    assert id3 != id1, "a different episode gets its own row"


def test_download_remove_for_episode_unknown_season(db: Path, tmp_path: Path):
    _seed_title(db)
    content = b"test file content"
    client = _client(lambda r: httpx.Response(200, content=content))
    dest = tmp_path / "downloads"
    mgr = DownloadManager(db_path=db, dest_dir=dest, client=client)

    async def body(m):
        m.start("h1", "https://cdn/a.mkv", title_id=1, episode=1,
                size_bytes=len(content), filename="a.mkv")
        m.start("h2", "https://cdn/b.mkv", title_id=1, episode=2,
                size_bytes=len(content), filename="b.mkv")
        await m.wait_all()
        return m.remove_for_episode(1, 1), m.list()

    removed, rows = _run(mgr, client, body)
    assert removed == 1
    assert [r["episode"] for r in rows] == [2]
    assert not (dest / "T" / "T E01.mkv").exists(), "episode 1 file deleted"
    assert (dest / "T" / "T E02.mkv").exists(), "episode 2 file kept"


def test_download_remove_for_title(db: Path, tmp_path: Path):
    _seed_title(db)
    content = b"test file content"
    client = _client(lambda r: httpx.Response(200, content=content))
    dest = tmp_path / "downloads"
    mgr = DownloadManager(db_path=db, dest_dir=dest, client=client)

    async def body(m):
        m.start("h1", "https://cdn/a.mkv", title_id=1, season=1, episode=1,
                size_bytes=len(content), filename="a.mkv")
        m.start("h2", "https://cdn/b.mkv", title_id=1, season=1, episode=2,
                size_bytes=len(content), filename="b.mkv")
        await m.wait_all()
        paths = [r["file_path"] for r in m.list()]
        return m.remove_for_title(1), m.list(), paths

    removed, rows, paths = _run(mgr, client, body)
    assert removed == 2
    assert rows == []
    assert not any(Path(p).exists() for p in paths)


# -- seasons ----------------------------------------------------------------

def test_seasons_download_and_play_independently(db: Path, tmp_path: Path):
    _seed_title(db, title="The Show")
    dest = tmp_path / "downloads"
    client = _client(lambda r: httpx.Response(200, content=r.url.path.encode()))
    mgr = DownloadManager(db_path=db, dest_dir=dest, client=client)
    ids = _run(mgr, client, lambda m: (
        m.start("h1", "https://cdn/s1e1.mkv", title_id=1, media_type="tv",
                season=1, episode=1, filename="Episode 01.mkv"),
        m.start("h2", "https://cdn/s2e1.mkv", title_id=1, media_type="tv",
                season=2, episode=1, filename="Episode 01.mkv"),
    ))
    assert ids[0] != ids[1], "S2E1 is not deduped against S1E1"
    s1 = dest / "The Show" / "Season 01" / "The Show S01E01.mkv"
    s2 = dest / "The Show" / "Season 02" / "The Show S02E01.mkv"
    assert s1.read_bytes() == b"/s1e1.mkv"
    assert s2.read_bytes() == b"/s2e1.mkv"
    assert local_file_for(str(db), 1, season=1, episode=1, media_type="tv") == str(s1)
    assert local_file_for(str(db), 1, season=2, episode=1, media_type="tv") == str(s2)

    client = _client(lambda r: httpx.Response(200))
    mgr = DownloadManager(db_path=db, dest_dir=dest, client=client)
    removed = _run(mgr, client, lambda m: m.remove_for_episode(1, 1, 2))
    assert removed == 1
    assert s1.exists() and not s2.exists(), "deleting S2E1 keeps S1E1"
    assert [(r["season"], r["episode"]) for r in _rows(db)] == [(1, 1)]


def test_local_file_for_unknown_season_only_when_unambiguous(db: Path, tmp_path: Path):
    f1 = tmp_path / "a.mkv"; f1.write_bytes(b"a")
    f2 = tmp_path / "b.mkv"; f2.write_bytes(b"b")
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO downloads (title_id, type, season, episode, hash, "
                 "file_path, status) VALUES (1, 'tv', NULL, 3, 'h', ?, 'done')",
                 (str(f1),))
    conn.commit(); conn.close()
    # Only one file for E3: a season-specific lookup may use it.
    assert local_file_for(str(db), 1, season=2, episode=3, media_type="tv") == str(f1)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO downloads (title_id, type, season, episode, hash, "
                 "file_path, status) VALUES (1, 'tv', NULL, 3, 'h2', ?, 'done')",
                 (str(f2),))
    conn.commit(); conn.close()
    # Two unknown-season files for E3: ambiguous, so no file.
    assert local_file_for(str(db), 1, season=2, episode=3, media_type="tv") is None


def test_build_library_matches_season_and_episode(db: Path, tmp_path: Path):
    _seed_title(db)
    f1 = tmp_path / "s1e1.mkv"; f1.write_bytes(b"1")
    f2 = tmp_path / "s2e1.mkv"; f2.write_bytes(b"2")
    conn = sqlite3.connect(db)
    for season, fp in ((2, f2), (1, f1)):
        conn.execute("INSERT INTO downloads (title_id, type, season, episode, hash, "
                     "file_path, status) VALUES (1, 'tv', ?, 1, 'h', ?, 'done')",
                     (season, str(fp)))
    conn.execute("INSERT INTO watch_progress (title_id, type, season, episode, "
                 "position_ms, duration_ms, completed) VALUES (1, 'tv', 1, 1, 0, 100, 1)")
    conn.execute("INSERT INTO watch_progress (title_id, type, season, episode, "
                 "position_ms, duration_ms, completed) VALUES (1, 'tv', 2, 1, 40, 100, 0)")
    conn.commit(); conn.close()
    eps = build_library(str(db))["titles"][0]["episodes"]
    assert [(e["season"], e["episode"]) for e in eps] == [(1, 1), (2, 1)]
    assert eps[0]["completed"] is True and eps[0]["position_ms"] == 0
    assert eps[1]["completed"] is False and eps[1]["position_ms"] == 40


# -- file names -------------------------------------------------------------

def test_movie_and_show_names(db: Path, tmp_path: Path):
    _seed_title(db, tmdb_id=5, type_="movie", title='Who: Are "We"?', year=2021)
    _seed_title(db, tmdb_id=6, type_="tv", title="Show", year=None)
    client = _client(lambda r: httpx.Response(200, content=b"x"))
    dest = tmp_path / "downloads"
    mgr = DownloadManager(db_path=db, dest_dir=dest, client=client)
    _run(mgr, client, lambda m: (
        m.start("h1", "https://cdn/x", title_id=5, media_type="movie",
                filename="Release.Name.2021.1080p.mkv"),
        m.start("h2", "https://cdn/y", title_id=6, media_type="tv", season=3,
                episode=12, filename="dir/ep.mp4"),
    ))
    assert (dest / "Who Are We (2021)" / "Who Are We (2021).mkv").exists()
    assert (dest / "Show" / "Season 03" / "Show S03E12.mp4").exists()


def test_same_leaf_name_for_two_titles_gives_two_files(db: Path, tmp_path: Path):
    _seed_title(db, tmdb_id=1, title="Alpha")
    _seed_title(db, tmdb_id=2, title="Beta")
    client = _client(lambda r: httpx.Response(200, content=r.url.path.encode()))
    dest = tmp_path / "downloads"
    mgr = DownloadManager(db_path=db, dest_dir=dest, client=client)
    _run(mgr, client, lambda m: (
        m.start("h1", "https://cdn/alpha", title_id=1, media_type="tv", season=1,
                episode=1, filename="Episode 01.mkv"),
        m.start("h2", "https://cdn/beta", title_id=2, media_type="tv", season=1,
                episode=1, filename="Episode 01.mkv"),
    ))
    rows = _rows(db)
    assert {r["status"] for r in rows} == {"done"}
    assert len({r["file_path"] for r in rows}) == 2
    got = {Path(r["file_path"]).read_bytes() for r in rows}
    assert got == {b"/alpha", b"/beta"}, "neither file was appended into the other"


def test_no_title_row_falls_back_to_hash_prefix(db: Path, tmp_path: Path):
    client = _client(lambda r: httpx.Response(200, content=b"x"))
    dest = tmp_path / "downloads"
    mgr = DownloadManager(db_path=db, dest_dir=dest, client=client)
    _run(mgr, client, lambda m: m.start("abcdef1234", "https://cdn/f", filename="f.mkv"))
    assert (dest / "abcdef12-f.mkv").exists()


# -- resume -----------------------------------------------------------------

def _prior_failed(db: Path, dest: Path, hash: str) -> None:
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO downloads (title_id, type, season, episode, hash, "
                 "file_path, status, error) VALUES (1, 'tv', 1, 1, ?, ?, 'failed', 'x')",
                 (hash, str(dest)))
    conn.commit(); conn.close()


def test_same_hash_retry_resumes(db: Path, tmp_path: Path):
    _seed_title(db)
    dest_dir = tmp_path / "downloads"
    target = dest_dir / "T" / "Season 01" / "T S01E01.mkv"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"hello")
    _prior_failed(db, target, "h1")
    ranges = []

    def handler(r):
        ranges.append(r.headers.get("range"))
        return httpx.Response(206, content=b"world",
                              headers={"content-range": "bytes 5-9/10"})

    client = _client(handler)
    mgr = DownloadManager(db_path=db, dest_dir=dest_dir, client=client)
    _run(mgr, client, lambda m: m.start("h1", "https://cdn/f", title_id=1,
                                        media_type="tv", season=1, episode=1,
                                        size_bytes=10, filename="f.mkv"))
    assert ranges == ["bytes=5-"]
    assert target.read_bytes() == b"helloworld"
    rows = _rows(db)
    assert len(rows) == 1, "the superseded failed row is gone"
    assert rows[0]["status"] == "done" and rows[0]["error"] is None


def test_different_hash_does_not_resume(db: Path, tmp_path: Path):
    _seed_title(db)
    dest_dir = tmp_path / "downloads"
    target = dest_dir / "T" / "Season 01" / "T S01E01.mkv"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"other release bytes")
    _prior_failed(db, target, "old-hash")
    ranges = []

    def handler(r):
        ranges.append(r.headers.get("range"))
        return httpx.Response(200, content=b"fresh")

    client = _client(handler)
    mgr = DownloadManager(db_path=db, dest_dir=dest_dir, client=client)
    _run(mgr, client, lambda m: m.start("new-hash", "https://cdn/f", title_id=1,
                                        media_type="tv", season=1, episode=1,
                                        filename="f.mkv"))
    assert ranges == [None]
    assert target.read_bytes() == b"fresh"


def test_remove_keeps_a_file_another_row_uses(db: Path, tmp_path: Path):
    f = tmp_path / "shared.mkv"; f.write_bytes(b"x")
    conn = sqlite3.connect(db)
    for status in ("failed", "done"):
        conn.execute("INSERT INTO downloads (title_id, type, episode, hash, "
                     "file_path, status) VALUES (1, 'tv', 1, 'h', ?, ?)",
                     (str(f), status))
    conn.commit(); conn.close()
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path)
    assert mgr.remove(1) is True
    assert f.exists(), "the done row's file survives removing the failed row"


# -- progress writes ----------------------------------------------------------

def test_large_download_writes_progress_rarely(db: Path, tmp_path: Path, monkeypatch):
    content = b"x" * (50 * 1024 * 1024)
    client = _client(lambda r: httpx.Response(200, content=content))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "downloads", client=client)
    calls = []
    real = mgr._db_update
    monkeypatch.setattr(mgr, "_db_update",
                        lambda dl_id, **f: (calls.append(f), real(dl_id, **f))[1])
    _run(mgr, client, lambda m: m.start("h", "https://cdn/f",
                                        size_bytes=len(content), filename="f.mkv"))
    rows = _rows(db)
    assert rows[0]["status"] == "done" and rows[0]["progress"] == 1.0
    assert len(calls) <= 12, f"{len(calls)} DB writes for one download"


def test_list_shows_live_progress(db: Path, tmp_path: Path):
    gate = asyncio.Event
    state = {}

    async def stream():
        yield b"a" * (2 * 1024 * 1024)
        state["half"].set()
        await state["go"].wait()
        yield b"b" * (2 * 1024 * 1024)

    async def handler(r):
        return httpx.Response(200, content=stream())

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "downloads", client=client)

    async def body(m):
        state["half"], state["go"] = gate(), gate()
        m.start("h", "https://cdn/f", size_bytes=4 * 1024 * 1024, filename="f.mkv")
        await state["half"].wait()
        await asyncio.sleep(0.05)
        mid = m.list()[0]["progress"]
        state["go"].set()
        return mid

    mid = _run(mgr, client, body)
    assert 0.4 < mid < 0.6, mid


# -- failure reasons ------------------------------------------------------------

def test_http_error_is_stored(db: Path, tmp_path: Path):
    client = _client(lambda r: httpx.Response(403))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "downloads", client=client)
    _run(mgr, client, lambda m: m.start("h", "https://cdn/f", filename="f.mkv"))
    row = _rows(db)[0]
    assert row["status"] == "failed"
    assert row["error"] == "HTTP 403 from the download server"


def test_timeout_is_stored(db: Path, tmp_path: Path):
    def handler(r):
        raise httpx.ReadTimeout("slow", request=r)
    client = _client(handler)
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "downloads", client=client)
    _run(mgr, client, lambda m: m.start("h", "https://cdn/f", filename="f.mkv"))
    assert _rows(db)[0]["error"] == "Connection timed out"


def test_error_texts():
    assert _error_text(OSError(errno.ENOSPC, "No space left")) == "Disk full"
    assert _error_text(OSError(errno.EACCES, "Access denied")) == \
        "Couldn't write the file: Access denied"
    assert len(_error_text(RuntimeError("x" * 500))) == 200


def test_cancelled_download_is_failed_with_reason(db: Path, tmp_path: Path):
    async def stream():
        yield b"a"
        await asyncio.sleep(30)
        yield b"b"

    async def handler(r):
        return httpx.Response(200, content=stream())

    for how, reason in (("close", dl_mod.STOPPED_ON_CLOSE), ("cancel", "Cancelled")):
        p = tmp_path / f"{how}.db"
        init_db(p)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        mgr = DownloadManager(db_path=p, dest_dir=tmp_path / how, client=client)

        async def go():
            async with mgr:
                dl_id = mgr.start("h", "https://cdn/f", filename="f.mkv")
                await _until(lambda: _rows(p)[0]["status"] == "downloading")
                if how == "cancel":
                    mgr.cancel(dl_id)
                    await mgr.wait_all()
            # "close": leaving the context cancels the running task.

        asyncio.run(go())
        asyncio.run(client.aclose())
        row = _rows(p)[0]
        assert (row["status"], row["error"]) == ("failed", reason), how


def test_reset_interrupted(db: Path, tmp_path: Path):
    conn = sqlite3.connect(db)
    for status in ("queued", "downloading", "done", "failed"):
        conn.execute("INSERT INTO downloads (title_id, type, hash, status) "
                     "VALUES (1, 'movie', 'h', ?)", (status,))
    conn.commit(); conn.close()
    n = DownloadManager(db_path=db, dest_dir=tmp_path).reset_interrupted()
    assert n == 2
    got = [(r["status"], r["error"]) for r in _rows(db)]
    assert got == [("failed", dl_mod.STOPPED_ON_CLOSE)] * 2 + [("done", None), ("failed", None)]


# -- migration --------------------------------------------------------------

_LEGACY_DOWNLOADS = """
CREATE TABLE downloads (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title_id     INTEGER NOT NULL,
    type         TEXT,
    episode      INTEGER,
    hash         TEXT NOT NULL,
    file_path    TEXT,
    size_bytes   INTEGER,
    status       TEXT NOT NULL DEFAULT 'queued',
    progress     REAL NOT NULL DEFAULT 0,
    created_at   TEXT,
    completed_at TEXT
);
CREATE TABLE watch_progress (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title_id INTEGER NOT NULL, type TEXT,
    season INTEGER, episode INTEGER, position_ms INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0, completed INTEGER NOT NULL DEFAULT 0,
    completed_at TEXT, updated_at TEXT, device TEXT
);
"""


def test_season_migration_backfills_and_backs_up(tmp_path: Path):
    p = tmp_path / "legacy.db"
    conn = sqlite3.connect(p)
    conn.executescript(_LEGACY_DOWNLOADS)
    conn.executemany(
        "INSERT INTO downloads (title_id, type, episode, hash, file_path, status) "
        "VALUES (?, ?, ?, 'h', ?, 'done')",
        [(1, "tv", 5, r"C:\dl\Show.S02E05.1080p.mkv"),
         (1, "tv", 6, r"C:\dl\Show - 06.mkv"),
         (2, "movie", None, r"C:\dl\Film.2020.S01E01ish.mkv")],
    )
    conn.commit(); conn.close()

    init_db(p)
    assert (tmp_path / "legacy.db.pre-download-season.bak").exists()
    rows = _rows(p)
    assert [r["season"] for r in rows] == [2, None, None]
    assert all("error" in r for r in rows)
    init_db(p)  # idempotent
    assert [r["season"] for r in _rows(p)] == [2, None, None]


def test_fresh_db_has_columns_and_no_backup(tmp_path: Path):
    p = tmp_path / "fresh.db"
    init_db(p)
    conn = sqlite3.connect(p)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(downloads)")}
    conn.close()
    assert {"season", "error"} <= cols
    assert not (tmp_path / "fresh.db.pre-download-season.bak").exists()


def test_remove_while_downloading_deletes_after_the_file_closes(db: Path, tmp_path: Path,
                                                                 monkeypatch):
    # Windows can't delete a file the download task still has open: remove()
    # used to unlink right after cancel() and fail with WinError 32 (the
    # frontend showed "Failed to fetch" until a second press).
    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(200):
                yield b"x" * 1024
                await asyncio.sleep(0.01)

    client = _client(lambda r: httpx.Response(200, stream=Slow()))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "downloads", client=client)
    unlinked = []
    started = {}
    real = dl_mod._unlink_quietly

    def spy(path):
        unlinked.append((path, started["id"] in mgr._tasks))
        real(path)
    monkeypatch.setattr(dl_mod, "_unlink_quietly", spy)

    async def body(m):
        dl_id = started["id"] = m.start("h", "https://cdn/f", size_bytes=200 * 1024,
                                        filename="f.mkv")
        await _until(lambda: Path(_rows(db)[0]["file_path"] or "?").exists())  # mid-stream
        path = _rows(db)[0]["file_path"]
        assert m.remove(dl_id) is True
        assert unlinked == [], "not deleted while the task has it open"
        return path

    path = _run(mgr, client, body)
    assert unlinked == [(path, False)], "deleted once the task had finished"
    assert not Path(path).exists()
    assert _rows(db) == []


def test_remove_logs_a_file_it_cannot_delete(db: Path, tmp_path: Path, monkeypatch, caplog):
    f = tmp_path / "busy.mkv"; f.write_bytes(b"x")
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO downloads (title_id, type, episode, hash, file_path, status) "
                 "VALUES (1, 'tv', 1, 'h', ?, 'done')", (str(f),))
    conn.commit(); conn.close()

    def busy(self, missing_ok=False):
        raise PermissionError(32, "being used by another process")
    monkeypatch.setattr(Path, "unlink", busy)
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path)
    assert mgr.remove(1) is True
    assert "couldn't delete" in caplog.text


# -- pausing for a source lookup (review 2026-12-09 §2) ----------------------

class _CountingBody(httpx.AsyncByteStream):
    """Ten 1 MB chunks; `read` counts how many the download pulled."""

    def __init__(self):
        self.read = 0

    async def __aiter__(self):
        for _ in range(10):
            self.read += 1
            yield b"x" * dl_mod.CHUNK_BYTES
            await asyncio.sleep(0)


async def _until(cond, timeout_s: float = 5.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_s
    while not cond():
        assert loop.time() < end, "timed out"
        await asyncio.sleep(0.01)


def test_downloads_stop_reading_during_a_lookup(db: Path, tmp_path: Path):
    _seed_title(db)
    stream = _CountingBody()
    client = _client(lambda r: httpx.Response(200, stream=stream))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)

    async def body(m):
        with m.paused_for_lookup():
            dl_id = m.start("h", "https://cdn/f.mkv", title_id=1, episode=1, season=1,
                            size_bytes=10 * dl_mod.CHUNK_BYTES)
            await _until(lambda: stream.read >= 1)
            await asyncio.sleep(0.3)
            read_while_paused = stream.read
        await _until(lambda: not m.is_active(dl_id))
        return read_while_paused

    read_while_paused = _run(mgr, client, body)
    # The first chunk (and the one after it, read ahead) arrive; then it waits.
    assert read_while_paused <= 2, read_while_paused
    assert stream.read == 10
    assert _rows(db)[0]["status"] == "done"


def test_a_lookup_never_holds_downloads_for_long(db: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(dl_mod, "LOOKUP_PAUSE_MAX_S", 0.2)
    _seed_title(db)
    stream = _CountingBody()
    client = _client(lambda r: httpx.Response(200, stream=stream))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)

    async def body(m):
        with m.paused_for_lookup():  # a lookup that doesn't end in time
            dl_id = m.start("h", "https://cdn/f.mkv", title_id=1, episode=1, season=1,
                            size_bytes=10 * dl_mod.CHUNK_BYTES)
            await _until(lambda: not m.is_active(dl_id))

    _run(mgr, client, body)
    assert stream.read == 10 and _rows(db)[0]["status"] == "done"


# -- what may be written ---------------------------------------------------------

@pytest.mark.parametrize("filename,url", [
    ("Some.Movie.2160p.mkv.exe", "https://cdn/x.mkv"), ("a/readme.txt", "https://cdn/x.mkv"),
    (None, "https://cdn/setup.exe"), (None, "https://cdn/x")])
def test_only_videos_are_ever_written(db: Path, tmp_path: Path, filename, url):
    _seed_title(db, type_="movie", title="Film")
    asked = []
    client = _client(lambda r: asked.append(r) or httpx.Response(200, content=b"body"))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)

    def body(m):
        with pytest.raises(dl_mod.DownloadRefused):
            m.start("h", url, title_id=1, media_type="movie", filename=filename)

    _run(mgr, client, body)
    assert not asked and _rows(db) == [] and list((tmp_path / "d").rglob("*")) == []


# -- a full disk -------------------------------------------------------------------

GB = 1024 ** 3


@pytest.fixture
def disk(monkeypatch):
    """disk["free"] is what Windows says is free."""
    free = {"free": 100 * GB}
    monkeypatch.setattr(dl_mod.shutil, "disk_usage",
                        lambda p: type("Usage", (), {"free": free["free"]})())
    return free


def _start(m, episode=1, **kw):
    return m.start("h", f"https://cdn/{episode}.mkv", title_id=1, media_type="tv", season=1,
                   episode=episode, **kw)


def test_a_download_that_wouldnt_fit_isnt_started(db: Path, tmp_path: Path, disk):
    _seed_title(db)
    disk["free"] = 11 * GB
    client = _client(lambda r: httpx.Response(200, content=b"body"))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)

    def body(m):
        with pytest.raises(dl_mod.NoSpace) as e:
            _start(m, size_bytes=10 * GB)
        assert str(e.value) == ("Not enough disk space. This needs 10.0 GB plus 2.0 GB to spare, "
                                "and 11.0 GB is free.")
        assert m.list() == []
        disk["free"] = 12 * GB
        _start(m, size_bytes=10 * GB)

    _run(mgr, client, body)
    assert [r["status"] for r in _rows(db)] == ["done"]


def test_what_running_downloads_still_need_isnt_free(db: Path, tmp_path: Path, disk):
    _seed_title(db)
    disk["free"] = 20 * GB
    client = _client(lambda r: httpx.Response(200, content=b"body"))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)

    async def body(m):
        _start(m, 1, size_bytes=12 * GB)
        with pytest.raises(dl_mod.NoSpace, match="8.0 GB is free after the downloads"):
            _start(m, 2, size_bytes=12 * GB)
        await m.wait_all()
        _start(m, 2, size_bytes=12 * GB)  # nothing is running any more

    _run(mgr, client, body)
    assert [r["status"] for r in _rows(db)] == ["done", "done"]


def test_a_retry_only_needs_room_for_the_rest(db: Path, tmp_path: Path, disk):
    _seed_title(db, type_="movie", title="M")
    dest = tmp_path / "d" / "M (2020)" / "M (2020).mkv"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"x" * 1000)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO downloads (title_id, type, hash, file_path, status) "
                 "VALUES (1, 'movie', 'h', ?, 'failed')", (str(dest),))
    conn.commit(); conn.close()
    disk["free"] = dl_mod.KEEP_FREE_BYTES + 500
    client = _client(lambda r: httpx.Response(206, content=b"y" * 500,
                                              headers={"content-range": "bytes 1000-1499/1500"}))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)

    def body(m):
        with pytest.raises(dl_mod.NoSpace):
            m.start("h", "https://cdn/m.mkv", title_id=1, media_type="movie", size_bytes=1501)
        assert [r["status"] for r in m.list()] == ["failed"], "the earlier try is still listed"
        m.start("h", "https://cdn/m.mkv", title_id=1, media_type="movie", size_bytes=1500)

    _run(mgr, client, body)
    assert dest.read_bytes() == b"x" * 1000 + b"y" * 500


def test_an_unknown_size_is_checked_once_the_server_says(db: Path, tmp_path: Path, disk):
    _seed_title(db)
    client = _client(lambda r: httpx.Response(200, headers={"content-length": str(200 * GB)},
                                              stream=_CountingBody()))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)
    _run(mgr, client, lambda m: _start(m))
    row = _rows(db)[0]
    assert row["status"] == "failed" and "This needs 200.0 GB" in row["error"]
    assert not Path(row["file_path"]).exists()

    disk["free"] = GB  # and with nothing known, there has to be some room
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)

    async def body():
        with pytest.raises(dl_mod.NoSpace, match="Only 1.0 GB is free"):
            _start(mgr, 2)
    asyncio.run(body())


def _full_database(mgr, monkeypatch):
    """The database takes nothing while full["on"]."""
    full, real = {"on": True}, mgr._db_update

    def update(dl_id, **fields):
        if full["on"]:
            e = sqlite3.OperationalError("database or disk is full")
            e.sqlite_errorcode = sqlite3.SQLITE_FULL
            raise e
        real(dl_id, **fields)

    monkeypatch.setattr(mgr, "_db_update", update)
    return full


def test_a_disk_that_fills_up_ends_as_failed_without_the_database(
        db: Path, tmp_path: Path, monkeypatch):
    _seed_title(db)
    client = _client(lambda r: httpx.Response(200, content=b"body"))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)
    full = _full_database(mgr, monkeypatch)

    class FullFile:
        def write(self, chunk):
            raise OSError(errno.ENOSPC, "No space left on device")

        def close(self):
            pass

    monkeypatch.setattr(dl_mod, "open", lambda *a: FullFile(), raising=False)

    async def body(m):
        first = _start(m)
        await m.wait_all()
        assert _rows(db)[0]["status"] == "queued", "the database never heard"
        [d] = m.list()
        assert (d["status"], d["error"]) == ("failed", "Disk full")
        assert m.row_state(first) == {"status": "failed", "error": "Disk full"}
        assert not m.has_episode(1, "tv", 1, 1)
        full["on"] = False
        m.list()  # the page asks every few seconds
        assert (_rows(db)[0]["status"], _rows(db)[0]["error"]) == ("failed", "Disk full")
        monkeypatch.delattr(dl_mod, "open")
        assert _start(m) != first

    _run(mgr, client, body)
    assert [r["status"] for r in _rows(db)] == ["done"]


def test_a_full_disk_gets_some_room_back(db: Path, tmp_path: Path, monkeypatch):
    """The partial file is kept to go on from, as after any failure, minus its
    end: SQLite can't even be read without any room."""
    _seed_title(db)
    monkeypatch.setattr(dl_mod, "ROOM_BYTES", 1000)
    served = []

    def handler(r):
        served.append(r.headers.get("range"))
        if len(served) == 1:
            return httpx.Response(200, stream=_CountingBody())
        return httpx.Response(206, content=b"end", headers={
            "content-range": f"bytes 0-2/{dl_mod.CHUNK_BYTES + 3}"})

    client = _client(handler)
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)

    class Fills:
        def __init__(self, path, mode):
            self.f = open(path, mode)

        def write(self, chunk):
            if self.f.tell() >= dl_mod.CHUNK_BYTES:
                raise OSError(errno.ENOSPC, "No space left on device")
            self.f.write(chunk)

        def close(self):
            self.f.close()

    monkeypatch.setattr(dl_mod, "open", Fills, raising=False)

    async def body(m):
        _start(m)
        await m.wait_all()
        [d] = m.list()
        assert (d["status"], d["error"]) == ("failed", "Disk full")
        assert Path(d["file_path"]).stat().st_size == dl_mod.CHUNK_BYTES - 1000
        monkeypatch.delattr(dl_mod, "open")
        _start(m)

    _run(mgr, client, body)
    assert served == [None, f"bytes={dl_mod.CHUNK_BYTES - 1000}-"]


def test_a_finished_download_is_finished_even_if_the_database_is_full(
        db: Path, tmp_path: Path, monkeypatch, caplog):
    _seed_title(db)
    monkeypatch.setattr(dl_mod, "PROGRESS_WRITE_INTERVAL_S", 0.0)
    client = _client(lambda r: httpx.Response(200, stream=_CountingBody()))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)
    full = _full_database(mgr, monkeypatch)

    async def body(m):
        _start(m, size_bytes=10 * dl_mod.CHUNK_BYTES)
        await m.wait_all()
        assert [d["status"] for d in m.list()] == ["done"]
        full["on"] = False

    _run(mgr, client, body)  # closing writes it
    assert _rows(db)[0]["status"] == "done"
    assert sum("couldn't save its row" in r.message for r in caplog.records) == 1, "not every second"


def test_running_without_a_task_is_failed_and_can_be_tried_again(db: Path, tmp_path: Path):
    _seed_title(db)
    dest = tmp_path / "d" / "T" / "Season 01" / "T S01E01.mkv"
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO downloads (title_id, type, season, episode, hash, file_path, status) "
                 "VALUES (1, 'tv', 1, 1, 'h', ?, 'downloading')", (str(dest),))
    conn.commit(); conn.close()
    client = _client(lambda r: httpx.Response(200, content=b"body"))
    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "d", client=client)

    def body(m):
        old = m.list()[0]
        assert (old["status"], old["error"]) == ("failed", dl_mod.STOPPED)
        assert not m.has_episode(1, "tv", 1, 1)
        assert _start(m) != old["id"]
        assert m.has_episode(1, "tv", 1, 1), "the new one is running"

    _run(mgr, client, body)
    assert [r["status"] for r in _rows(db)] == ["done"], "in place of the old row"


def test_a_full_database_reads_as_disk_full(db: Path):
    e = sqlite3.OperationalError("database or disk is full")
    e.sqlite_errorcode = sqlite3.SQLITE_FULL
    assert _error_text(e) == "Disk full"
