"""Cloud storage sync engine + one-time Trakt import (P-M5).

Local is the source of truth. The cloud section syncs per-title JSON docs
(storage.py) to a StorageBackend; the merge rule is LWW by updated_at.
``import_from_trakt`` is a one-time import: Trakt watch history -> local
titles + watch_progress, which the cloud sync then propagates. The ongoing
Trakt sync (push/pull) was dropped in P-M5.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Callable, NamedTuple

from app.storage import (DOC_VERSION, StorageBackend, WriteSkipped, build_doc,
                         doc_problem, make_key, parse_key)
from app.title_identity import TYPES, resolve_type
from app.trakt import TraktClient
from app.watch import _device_id

log = logging.getLogger("app.sync")


def _conn(db_path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def _now_sqlite(conn: sqlite3.Connection) -> str:
    """datetime('now') - same format as the schema's updated_at default."""
    return conn.execute("SELECT datetime('now')").fetchone()[0]


def _get_setting(db_path, key: str) -> str | None:
    conn = _conn(db_path)
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def _set_setting(db_path, key: str, value: str) -> None:
    conn = _conn(db_path)
    try:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        conn.commit()
    finally:
        conn.close()


def _find_progress(
    conn: sqlite3.Connection, title_id: int, season: int | None,
    episode: int | None, media_type: str,
) -> sqlite3.Row | None:
    # NULL-safe match on (season, episode), within the title's media type.
    s = -1 if season is None else season
    e = -1 if episode is None else episode
    return conn.execute(
        "SELECT * FROM watch_progress WHERE title_id = ? AND type = ? AND "
        "COALESCE(season, -1) = ? AND COALESCE(episode, -1) = ?",
        (title_id, media_type, s, e),
    ).fetchone()


# --- One-time Trakt import (P-M5) ------------------------------------------------
# Trakt watch history -> local titles + watch_progress. One-shot: the user
# imports their past once, and the cloud sync below then propagates the rows.
# LWW on progress: a strictly-newer local row wins (the user may have
# re-watched and be mid-way locally).


def _parse_history_item(item: dict) -> dict | None:
    """Extract (tmdb_id, type, title, year, season, episode, played_at) from a
    Trakt /users/{u}/history item. Returns None when the item carries no TMDB
    id (or, for an episode, no season/number).

    The item's date is `watched_at`. An episode item carries `show` NEXT TO
    `episode`, not inside it:
        {"watched_at": "...Z", "type": "episode",
         "episode": {"season": 8, "number": 9, "ids": {...}},
         "show": {"title": "The Rookie", "year": 2018, "ids": {"tmdb": 79744}}}
    Movies key on (tmdb_id, None, None); episodes key on the SHOW's tmdb_id +
    the episode's season/number (watch_progress is keyed by tmdb_id app-wide).
    """
    played_at = item.get("watched_at") or ""
    typ = item.get("type")
    if typ == "movie":
        node = item.get("movie") or {}
        tmdb_id = (node.get("ids") or {}).get("tmdb")
        if not tmdb_id:
            return None
        return {
            "tmdb_id": int(tmdb_id),
            "type": "movie",
            "title": node.get("title"),
            "year": node.get("year"),
            "season": None,
            "episode": None,
            "played_at": played_at,
        }
    if typ == "episode":
        node = item.get("episode") or {}
        show = item.get("show") or {}
        tmdb_id = (show.get("ids") or {}).get("tmdb")
        season, number = node.get("season"), node.get("number")
        if not tmdb_id or not isinstance(season, int) or not isinstance(number, int):
            return None
        return {
            "tmdb_id": int(tmdb_id),
            "type": "tv",
            "title": show.get("title"),
            "year": show.get("year"),
            "season": season,
            "episode": number,
            "played_at": played_at,
        }
    return None


async def import_from_trakt(client: TraktClient, db_path) -> dict:
    """One-time Trakt import (P-M5): the user's full watch history -> local DB.

    Pulls the full history, dedupes replays (max watched_at per
    (tmdb_id, season, episode)), creates minimal titles rows for unknown
    titles, and LWW-merges watch_progress (a strictly-newer local row wins).
    The cloud sync then propagates the created rows. Returns
    {imported, titles_created, skipped, error}. Per-item failures are recorded
    in "error" and never abort the import.
    """
    if not client.is_authenticated():
        return {
            "imported": 0,
            "titles_created": 0,
            "skipped": 0,
            "error": "not authenticated",
        }
    history = await client.get_all_history()
    conn = _conn(db_path)
    imported = 0
    titles_created = 0
    skipped = 0
    errors: list[str] = []
    try:
        device = _get_setting(db_path, "device_id") or "default"
        now = _now_sqlite(conn)
        # Dedupe replays: keep the max played_at per (tmdb_id, season, episode).
        # played_at is ISO-8601 "…Z", so a lexicographic compare is safe.
        deduped: dict[tuple, dict] = {}
        for item in history:
            if not isinstance(item, dict):
                continue
            parsed = _parse_history_item(item)
            if parsed is None:
                skipped += 1  # no TMDB id
                continue
            key = (parsed["tmdb_id"], parsed["season"], parsed["episode"])
            cur = deduped.get(key)
            if cur is None or parsed["played_at"] > cur["played_at"]:
                deduped[key] = parsed
        for p in deduped.values():
            try:
                # TITLE: create a minimal row only if the title is unknown.
                title = conn.execute(
                    "SELECT id FROM titles WHERE tmdb_id = ? AND type = ?",
                    (p["tmdb_id"], p["type"]),
                ).fetchone()
                if title is None:
                    conn.execute(
                        "INSERT INTO titles (tmdb_id, type, title, year, device, "
                        "updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            p["tmdb_id"], p["type"], p["title"], p["year"],
                            device, now,
                        ),
                    )
                    titles_created += 1
                # PROGRESS: LWW — a strictly-newer local row wins.
                row = _find_progress(
                    conn, p["tmdb_id"], p["season"], p["episode"], p["type"]
                )
                if row is None:
                    conn.execute(
                        "INSERT INTO watch_progress (title_id, type, season, "
                        "episode, completed, completed_at, device, updated_at) "
                        "VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
                        (
                            p["tmdb_id"], p["type"], p["season"], p["episode"],
                            p["played_at"], device, now,
                        ),
                    )
                    imported += 1
                elif normalize_ts(p["played_at"]) > normalize_ts(row["updated_at"]):
                    conn.execute(
                        "UPDATE watch_progress SET completed = 1, completed_at = "
                        "?, device = ?, updated_at = ? WHERE id = ?",
                        (p["played_at"], device, now, row["id"]),
                    )
                    imported += 1
                else:
                    skipped += 1  # local state wins
                    if row["completed"] and not row["completed_at"] and p["played_at"]:
                        # Fill a missing watch date (rows from the earlier,
                        # broken import have ""), without touching updated_at.
                        conn.execute(
                            "UPDATE watch_progress SET completed_at = ? WHERE id = ?",
                            (p["played_at"], row["id"]),
                        )
            except Exception as e:
                errors.append(f"{p['tmdb_id']}: {type(e).__name__}")
        conn.commit()
    finally:
        conn.close()
    error = "; ".join(errors) if errors else None
    # Record the import so /trakt/status can report it.
    _set_setting(db_path, "trakt_last_import_at", now)
    _set_setting(db_path, "trakt_last_import_count", str(imported))
    return {
        "imported": imported,
        "titles_created": titles_created,
        "skipped": skipped,
        "error": error,
    }


# --- Cloud storage sync (P-M3) -------------------------------------------------
# Replaces Trakt as the sync layer: per-title JSON docs (storage.py) live in
# a StorageBackend (local folder today, Google Drive in P-M4). Merge rule is
# LWW by updated_at; both sides store UTC, so after normalize_ts a
# lexicographic compare is safe.

def normalize_ts(value: str | None) -> str:
    """Normalize a doc-form ('2026-11-13T10:20:30Z') or SQLite-form
    ('2026-11-13 10:20:30') timestamp to the SQLite form for compare.

    Both forms are UTC; mapping to one shape makes LWW a plain lexicographic
    compare. Empty/None -> "" (sorts before any real timestamp).
    """
    if not value:
        return ""
    return value.replace("T", " ").replace("Z", "")


def build_title_doc(conn: sqlite3.Connection, tmdb_id: int,
                    media_type: str) -> dict | None:
    """Assemble a per-title doc from a titles row + its watch_progress rows.

    watch_progress.title_id IS the tmdb_id app-wide, and (tmdb_id, type) names
    a title (movie and tv ids collide), so both are matched on the pair.
    Returns None when the title row does not exist.
    """
    title = conn.execute(
        "SELECT * FROM titles WHERE tmdb_id = ? AND type = ?",
        (tmdb_id, media_type),
    ).fetchone()
    if title is None:
        return None
    rows = conn.execute(
        "SELECT * FROM watch_progress WHERE title_id = ? AND type = ?",
        (tmdb_id, media_type),
    ).fetchall()
    watch = [
        {
            "season": r["season"],
            "episode": r["episode"],
            "position_ms": r["position_ms"],
            "duration_ms": r["duration_ms"],
            "completed": r["completed"],
            "completed_at": r["completed_at"],
            "device": r["device"],
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]
    # genres round-trips as a JSON list in the doc (merge json.dumps it back),
    # so parse the DB's TEXT column here.
    raw_genres = title["genres"]
    try:
        genres = json.loads(raw_genres) if raw_genres else []
    except (json.JSONDecodeError, TypeError):
        genres = []
    if not isinstance(genres, list):
        genres = []
    title_dict = {
        "tmdb_id": title["tmdb_id"],
        "type": title["type"],
        "title": title["title"],
        "year": title["year"],
        "imdb_id": title["imdb_id"],
        "overview": title["overview"],
        "genres": genres,
        "poster_path": title["poster_path"],
        "backdrop_path": title["backdrop_path"],
        "device": title["device"],
        "updated_at": title["updated_at"],
    }
    doc = build_doc(
        tmdb_id=tmdb_id,
        type=title["type"],
        title=title_dict,
        watch=watch,
        device=title["device"],
    )
    # "Remove from Continue Watching" (v0.3.0 item 22). An optional extra key
    # rather than a DOC_VERSION bump: old clients' doc_is_valid rejects any
    # other version (which would break their whole sync), and their
    # _merge_doc ignores keys it doesn't know.
    hidden = conn.execute(
        "SELECT hidden_at FROM continue_hidden WHERE title_id = ? AND type = ?",
        (tmdb_id, media_type),
    ).fetchone()
    if hidden is not None and hidden["hidden_at"]:
        doc["hidden_at"] = normalize_ts(hidden["hidden_at"])
    # The anime season layout choice (v0.4.0), an optional key like
    # hidden_at: synced from the start so both PCs show the same seasons.
    layout = conn.execute(
        "SELECT choice, chosen_at FROM season_layout WHERE title_id = ? AND type = ?",
        (tmdb_id, media_type),
    ).fetchone()
    if layout is not None and layout["choice"] and layout["chosen_at"]:
        doc["season_layout"] = {"choice": layout["choice"],
                                "chosen_at": normalize_ts(layout["chosen_at"])}
    return doc


def build_local_doc(db_path, key: str) -> dict | None:
    """Build the doc for *key* from the local DB on its own connection.

    Returns None when the title row does not exist. Thread-safe: a per-call
    connection means parallel push workers can each build their own doc.
    """
    t_type, tmdb_id = parse_key(key)
    conn = _conn(db_path)
    try:
        return build_title_doc(conn, tmdb_id, t_type)
    finally:
        conn.close()


class UnreadableDoc(Exception):
    """The title's doc on Drive isn't one this version can merge (see
    storage.doc_problem): the title is skipped and the doc never written
    over. *first*: not reported before."""

    def __init__(self, message: str, first: bool):
        super().__init__(message)
        self.first = first


# (database, key) -> (version, problem) of the docs left alone, for as long
# as the app runs. Such a doc is reported once, not on every sync, and isn't
# downloaded again until it changes. Not stored: after an update of the app
# it has to be read again.
_unreadable: dict[tuple[str, str], tuple[str | None, str]] = {}


def _note_unreadable(db_path, key: str, version: str | None,
                     problem: str) -> UnreadableDoc:
    k = (str(db_path), key)
    first = _unreadable.get(k) != (version, problem)
    _unreadable[k] = (version, problem)
    return UnreadableDoc(
        f"{key}: skipped, its doc on Drive is left as it is: {problem}", first)


def _known_unreadable(db_path, key: str, version: str | None) -> UnreadableDoc | None:
    known = _unreadable.get((str(db_path), key))
    if version is None or known is None or known[0] != version:
        return None
    return _note_unreadable(db_path, key, *known)


def push_title(backend, db_path, key: str,
               deadline: float | None = None) -> bool:
    """Build the doc for *key* from the local DB and write it to *backend*.

    Returns False (and writes nothing) when the title row does not exist.
    *deadline* goes to write_title (closing the app), which raises
    WriteSkipped instead of starting a write it may not finish.
    """
    doc = build_local_doc(db_path, key)
    if doc is None:
        return False
    _write_doc(backend, db_path, key, doc, deadline)
    return True


def _write_doc(backend, db_path, key: str, doc: dict,
               deadline: float | None = None) -> None:
    """Write *doc* (built from this PC's data), without losing what the
    other PC wrote (v0.4.4).

    A write replaces the whole doc, so when Drive holds a version this PC
    hasn't merged, it's merged first and the doc built again. Before, an
    episode the HTPC had just pushed was gone from Drive once the dev PC
    pushed the same show. A failed read fails the push, which is retried,
    and a doc this version can't merge is left alone (UnreadableDoc).

    The new version is recorded as seen, so the next sync doesn't download
    our own push. Safe because everything in *doc* came from the local DB:
    reading it back could change nothing here. A version seen before is
    still merged when it holds something this PC's data doesn't (a hide for
    a title this PC didn't have yet, v0.5.1). The other PC's next write has
    a new version, so it's still read. Recording is best effort: without it
    the doc is read once more."""
    kwargs: dict = {} if deadline is None else {"deadline": deadline}
    scope = getattr(backend, "seen_scope", None)
    if scope:
        version = backend.title_version(key)
        seen, times = _seen(db_path, scope, key)
        if ((version != seen or times is None or _has_newer(times, _row_times(doc)))
                and _merge_remote(backend, db_path, key, version)):
            doc = build_local_doc(db_path, key) or doc
        # Both are in doc now. *seen* too: a file we wrote seconds ago may
        # not be listed yet, and leaving it makes two docs for one title.
        kwargs["replaces"] = (version, seen)
    else:
        try:
            there = backend.read_title(key)
        except ValueError:
            there = None  # corrupt: ours replaces it
        problem = None if there is None else doc_problem(there)
        if problem:
            raise _note_unreadable(db_path, key, None, problem)
    version = backend.write_title(key, doc, **kwargs)
    if not version or not scope:
        return
    try:
        conn = _conn(db_path)
        try:
            _record_seen(conn, scope, key, version, [doc])
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        log.warning("push %s: version not recorded: %s", key, e)


def doc_data_ts(doc: dict) -> str:
    """The doc's data timestamp: the max (lexicographic, after normalize_ts)
    of the title row's updated_at, every watch row's updated_at and the
    optional hidden_at (so a hide makes the local doc newer and gets pushed).

    Deliberately NOT the doc's top-level updated_at: build_doc stamps that
    with the build time (now_iso), which is not comparable across sides. The
    data rows' timestamps are the LWW-relevant values. Returns "" when
    nothing is present (sorts before any real timestamp).

    What to push is decided row by row (_row_times) since v0.5.1; this is
    stored for the versions before it (db.py, remote_seen).
    """
    ts: list[str] = []
    t = doc.get("title") or {}
    if t.get("updated_at"):
        ts.append(normalize_ts(t["updated_at"]))
    for w in doc.get("watch") or []:
        if w.get("updated_at"):
            ts.append(normalize_ts(w["updated_at"]))
    if doc.get("hidden_at"):
        ts.append(normalize_ts(doc["hidden_at"]))
    layout = doc.get("season_layout")
    if isinstance(layout, dict) and layout.get("chosen_at"):
        ts.append(normalize_ts(layout["chosen_at"]))
    return max(ts) if ts else ""


def _row_times(*docs: dict) -> dict[str, str]:
    """When each part of a title's doc last changed: {"title": time, "1x5":
    time, ...}, plus "hidden" and "layout" when the doc has them. With more
    than one copy of the doc, the newest time of each."""
    times = {"title": ""}

    def add(name: str, value) -> None:
        times[name] = max(times.get(name, ""), normalize_ts(value))

    for doc in docs:
        add("title", (doc.get("title") or {}).get("updated_at"))
        for w in doc.get("watch") or []:
            add(_watch_name(w.get("season"), w.get("episode")), w.get("updated_at"))
        if doc.get("hidden_at"):
            add("hidden", doc["hidden_at"])
        if (doc.get("season_layout") or {}).get("chosen_at"):
            add("layout", doc["season_layout"]["chosen_at"])
    return times


def _watch_name(season: int | None, episode: int | None) -> str:
    return "movie" if season is None and episode is None else f"{season}x{episode}"


def _has_newer(mine: dict[str, str], theirs: dict[str, str]) -> bool:
    """Is there a row in *mine* that *theirs* lacks or has an older version
    of? Row by row: one newest time for a whole title hid an episode watched
    offline once the other PC had watched a later one (until v0.5.0). Equal
    times never count, whatever the values: the merge changes nothing then,
    so the two PCs would push back and forth for good."""
    return any(name not in theirs or ts > theirs[name] for name, ts in mine.items())


def pull(backend, db_path) -> tuple[int, list[str], dict[str, dict]]:
    """Pull every stored doc and LWW-merge it into the local DB.

    Docs are read in parallel (httpx.Client is safe to share across threads);
    the merge stays single-threaded on one connection. One bad doc must not
    abort the pull: a per-title exception is recorded as
    "key: TypeName: msg" and the loop continues. Returns
    (rows_changed, errors, remote_docs) where remote_docs maps each key whose
    doc read succeeded to its doc (keys that raised or returned None are
    absent).
    """
    pulled = _pull(backend, db_path)
    return pulled.changed, pulled.errors, pulled.docs


def _load_seen(conn: sqlite3.Connection,
               scope: str) -> dict[str, tuple[str, dict[str, str] | None]]:
    """{key: (version, row times)} for *scope*; rows of any other scope (an
    earlier HomeMedia folder) are dropped. No row times: recorded by a
    version before v0.5.1, so nobody compared the doc row by row yet and it
    has to be read again. That happens once per doc, also when a sync in
    between fails."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS remote_seen (scope TEXT NOT NULL, "
        "key TEXT NOT NULL, version TEXT NOT NULL, data_ts TEXT NOT NULL, "
        "row_times TEXT, PRIMARY KEY (scope, key))")
    conn.execute("DELETE FROM remote_seen WHERE scope != ?", (scope,))
    rows = conn.execute(
        "SELECT key, version, row_times FROM remote_seen WHERE scope = ?", (scope,)
    ).fetchall()
    conn.commit()
    return {r["key"]: (r["version"], _parse_times(r["version"], r["row_times"]))
            for r in rows}


def _record_seen(conn: sqlite3.Connection, scope: str, key: str,
                 version: str, docs: list[dict]) -> None:
    """*docs*: every copy that *version* covers."""
    conn.execute(
        "INSERT INTO remote_seen (scope, key, version, data_ts, row_times) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(scope, key) DO UPDATE SET "
        "version = excluded.version, data_ts = excluded.data_ts, "
        "row_times = excluded.row_times",
        (scope, key, version, max(map(doc_data_ts, docs)),
         json.dumps({"version": version, "format": DOC_VERSION,
                     "times": _row_times(*docs)})))


def _parse_times(version: str, stored: str | None) -> dict[str, str] | None:
    """The row times _record_seen stored with *version*. None when another
    version of the app wrote the row: v0.5.0 updates the version and leaves
    the times, and one with a higher DOC_VERSION read more than we can."""
    if not stored:
        return None
    seen = json.loads(stored)
    if seen["version"] != version or seen["format"] != DOC_VERSION:
        return None
    return seen["times"]


def _seen(db_path, scope: str, key: str) -> tuple[str | None, dict[str, str] | None]:
    """(version, row times) of the doc this PC last merged or wrote."""
    conn = _conn(db_path)
    try:
        row = conn.execute(
            "SELECT version, row_times FROM remote_seen WHERE scope = ? AND key = ?",
            (scope, key)).fetchone()
        return (row["version"], _parse_times(*row)) if row else (None, None)
    except sqlite3.OperationalError:  # no table yet: nothing was read
        return None, None
    finally:
        conn.close()


def _merge_remote(backend, db_path, key: str, version: str | None) -> int:
    """Read and merge every copy of *key*'s doc; returns how many. A corrupt
    doc counts as none (the push that follows heals it), and so does a file
    that's gone since the listing."""
    if version is None:
        return 0
    known = _known_unreadable(db_path, key, version)
    if known is not None:
        raise known
    try:
        docs = backend.read_copies(key, missing_ok=True)
    except ValueError:
        return 0
    if not docs:
        return 0
    problem = next(filter(None, map(doc_problem, docs)), None)
    if problem:
        raise _note_unreadable(db_path, key, version, problem)
    conn = _conn(db_path)
    try:
        for doc in docs:
            _merge_doc(conn, doc)
        # Not recorded as seen here: the write that follows replaces it.
        conn.commit()
    finally:
        conn.close()
    log.info("push %s: merged %d cop%s from Drive first",
             key, len(docs), "y" if len(docs) == 1 else "ies")
    return len(docs)


class _Pulled(NamedTuple):
    changed: int             # rows changed here
    errors: list[str]
    known_errors: list[str]  # reported before (see _unreadable)
    docs: dict[str, dict]    # the docs that were read
    # Not read or not merged (a network error or timeout, a doc from a newer
    # version of the app; not a doc that is absent or corrupt): they must not
    # be pushed, since we don't know what we'd write over.
    unread: set[str]
    # What Drive has, by key: _row_times of the docs read now, and the stored
    # ones for those that hadn't changed.
    times: dict[str, dict[str, str]]
    skipped: int             # how many hadn't changed


def _pull(backend, db_path) -> _Pulled:
    """pull(), plus what sync_all_cloud needs to decide what to push.

    Each read is its own future. It was pool.map, whose results iterator
    stops for good at the first read that raises: on 2026-12-09 one Drive
    ReadTimeout made every later title fail with StopIteration, and the
    loop then pushed 30 titles over remote docs it never read.

    A doc whose version (backend.list_versions) is the one this PC last read
    and merged isn't downloaded again: its data is already here. Reading
    all of them every 5 minutes was most of the sync's Drive requests, and
    of its timeouts. Its stored row times take its place in sync_all_cloud's
    push check. A version is recorded only after its doc merged without
    error, so a failed merge is retried on the next sync. A push records the
    version it wrote (_write_doc)."""
    keys = backend.list_titles()
    versions = backend.list_versions() if hasattr(backend, "list_versions") else None
    scope = getattr(backend, "seen_scope", None)
    seen: dict[str, tuple[str, dict[str, str] | None]] = {}
    if versions is not None and scope:
        conn = _conn(db_path)
        try:
            seen = _load_seen(conn, scope)
        finally:
            conn.close()
    times: dict[str, dict[str, str]] = {}
    to_read: list[str] = []
    errors: list[str] = []
    known_errors: list[str] = []
    unread: set[str] = set()

    def leave_alone(key: str, why: UnreadableDoc) -> None:
        unread.add(key)
        (errors if why.first else known_errors).append(str(why))

    for key in keys:
        left = _known_unreadable(db_path, key, versions.get(key) if versions else None)
        if left is not None:
            leave_alone(key, left)
            continue
        version, known_times = seen.get(key, (None, None))
        if version and known_times is not None and versions.get(key) == version:
            times[key] = known_times
        else:
            to_read.append(key)
    skipped = len(times)
    remote_docs: dict[str, dict] = {}
    remote_copies: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        # Every copy, when a title has more than one: each can hold progress
        # the others don't.
        read = getattr(backend, "read_copies", None) or (
            lambda key: [d for d in [backend.read_title(key)] if d is not None])
        futures = {key: pool.submit(read, key) for key in to_read}
        for key, fut in futures.items():
            try:
                copies = fut.result()
            except ValueError as e:
                # A corrupt doc (bad JSON): pushing ours over it heals it.
                errors.append(f"{key}: {type(e).__name__}: {e}")
                continue
            except Exception as e:
                errors.append(f"{key}: {type(e).__name__}: {e}")
                unread.add(key)
                continue
            problems = [doc_problem(doc) for doc in copies]
            if any(problems):
                leave_alone(key, _note_unreadable(
                    db_path, key, versions.get(key) if versions else None,
                    next(filter(None, problems))))
                # What the title's other copies hold is still welcome here.
                copies = [d for d, p in zip(copies, problems) if p is None]
            else:
                _unreadable.pop((str(db_path), key), None)
            if copies:
                remote_copies[key] = copies
                remote_docs[key] = copies[-1]
                times[key] = _row_times(*copies)

    conn = _conn(db_path)
    rows_changed = 0
    try:
        for key, copies in remote_copies.items():
            try:
                for doc in copies:
                    rows_changed += _merge_doc(conn, doc)
            except Exception as e:
                errors.append(f"{key}: {type(e).__name__}: {e}")
                unread.add(key)  # ours doesn't hold what it has: no push
                continue
            version = versions.get(key) if versions is not None else None
            if version and scope and key not in unread:
                _record_seen(conn, scope, key, version, copies)
        conn.commit()
    finally:
        conn.close()
    return _Pulled(rows_changed, errors, known_errors, remote_docs, unread,
                   times, skipped)


def _valid_watch_entries(watch, media_type: str) -> list[dict]:
    """The doc's watch entries that belong to a title of this media type.

    Episode rows in a movie doc came from the old tmdb_id-only bug (a show's
    progress pushed under movies/<id>); they are not this title's.
    """
    out = []
    for w in watch or []:
        if not isinstance(w, dict):
            continue
        if media_type == "movie" and (
            w.get("season") is not None or w.get("episode") is not None
        ):
            continue
        out.append(w)
    return out


def _merge_doc(conn: sqlite3.Connection, doc: dict) -> int:
    """LWW-merge one per-title doc into the local DB. Returns rows changed.

    A doc whose (tmdb_id, type) has no local title row creates one only if
    the doc carries watch progress valid for its type, a hide or a season
    layout (v0.5.1), so a fresh machine gets the other machine's progress
    (and Continue Watching) on its first sync (PLAN S16: "a fresh machine
    pulling the folder gets library + watch state"). The row is copied from the doc with its updated_at and device
    verbatim, so the next push comparison finds nothing newer and nothing is
    re-pushed. Docs without any of these (titles that were only browsed, or
    a movie doc holding only episode rows from the old tmdb_id-only bug) are
    still skipped, so browsing on one PC doesn't fill the other's DB.

    For the title and each watch entry the strictly-newer updated_at wins, and
    the winner's
    updated_at is stored verbatim (provenance) -- never re-stamped with
    datetime('now'), which would corrupt LWW ordering on the next merge. Local
    watch rows absent from the doc are kept (they get pushed later).
    """
    tmdb_id = doc.get("tmdb_id")
    t = doc.get("title") or {}
    media_type = doc.get("type") or t.get("type")
    if media_type not in TYPES:
        return 0
    # (tmdb_id, type) names the title: a movies/79744 doc only ever touches
    # the movie 79744 row, never tv 79744 (and vice versa).
    row = conn.execute(
        "SELECT * FROM titles WHERE tmdb_id = ? AND type = ?",
        (tmdb_id, media_type),
    ).fetchone()
    changed = 0
    if row is None:
        # A hide or a layout can be for a title that was never watched.
        if not (_valid_watch_entries(doc.get("watch"), media_type)
                or doc.get("hidden_at") or doc.get("season_layout")):
            return 0
        conn.execute(
            "INSERT INTO titles (tmdb_id, type, title, year, imdb_id, overview, "
            "genres, poster_path, backdrop_path, device, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tmdb_id,
                media_type,
                # titles.title is NOT NULL; the next typed TMDB lookup
                # (Continue Watching resolves every card) rewrites it.
                t.get("title") or f"#{tmdb_id}",
                t.get("year"),
                t.get("imdb_id"),
                t.get("overview"),
                json.dumps(t.get("genres") or []),
                t.get("poster_path"),
                t.get("backdrop_path"),
                t.get("device"),
                t.get("updated_at"),
            ),
        )
        changed += 1
        row = conn.execute(
            "SELECT * FROM titles WHERE tmdb_id = ? AND type = ?",
            (tmdb_id, media_type),
        ).fetchone()

    if normalize_ts(t.get("updated_at")) > normalize_ts(row["updated_at"]):
        conn.execute(
            "UPDATE titles SET title = ?, year = ?, imdb_id = ?, "
            "overview = ?, genres = ?, poster_path = ?, backdrop_path = ?, "
            "device = ?, updated_at = ? WHERE id = ?",
            (
                t.get("title"),
                t.get("year"),
                t.get("imdb_id"),
                t.get("overview"),
                json.dumps(t.get("genres") or []),
                t.get("poster_path"),
                t.get("backdrop_path"),
                t.get("device"),
                t.get("updated_at"),
                row["id"],
            ),
        )
        changed += 1

    for w in _valid_watch_entries(doc.get("watch"), media_type):
        season = w.get("season")
        episode = w.get("episode")
        local = _find_progress(conn, tmdb_id, season, episode, media_type)
        if local is None:
            conn.execute(
                "INSERT INTO watch_progress (title_id, type, season, episode, "
                "position_ms, duration_ms, completed, completed_at, device, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    tmdb_id,
                    media_type,
                    season,
                    episode,
                    w.get("position_ms", 0),
                    w.get("duration_ms", 0),
                    w.get("completed", 0),
                    w.get("completed_at"),
                    w.get("device"),
                    w.get("updated_at"),
                ),
            )
            changed += 1
        elif normalize_ts(w.get("updated_at")) > normalize_ts(local["updated_at"]):
            conn.execute(
                "UPDATE watch_progress SET position_ms = ?, duration_ms = ?, "
                "completed = ?, completed_at = ?, device = ?, updated_at = ? "
                "WHERE id = ?",
                (
                    w.get("position_ms", 0),
                    w.get("duration_ms", 0),
                    w.get("completed", 0),
                    w.get("completed_at"),
                    w.get("device"),
                    w.get("updated_at"),
                    local["id"],
                ),
            )
            changed += 1

    changed += _merge_hidden(conn, tmdb_id, media_type, doc.get("hidden_at"))
    changed += _merge_season_layout(conn, tmdb_id, media_type, doc.get("season_layout"))
    return changed


def _merge_hidden(conn: sqlite3.Connection, tmdb_id: int, media_type: str,
                  hidden_at) -> int:
    """LWW-merge a doc's hidden_at into continue_hidden. Returns rows changed.

    A newer value (or no local row) is stored as the doc has it (only put in
    SQLite form, which 0.3.0 docs already use), never re-stamped with now,
    like the watch rows.
    An older value or none (a doc from a 0.2.x client) leaves the local row
    alone: sync never deletes, and un-hiding needs no state of its own
    (watching again makes last_watched newer than hidden_at on both PCs).
    """
    if not isinstance(hidden_at, str) or not hidden_at:
        return 0
    hidden_at = normalize_ts(hidden_at)
    local = conn.execute(
        "SELECT hidden_at FROM continue_hidden WHERE title_id = ? AND type = ?",
        (tmdb_id, media_type),
    ).fetchone()
    if local is not None and hidden_at <= normalize_ts(local["hidden_at"]):
        return 0
    conn.execute(
        "INSERT INTO continue_hidden (title_id, type, hidden_at) VALUES (?, ?, ?) "
        "ON CONFLICT(title_id, type) DO UPDATE SET hidden_at = excluded.hidden_at",
        (tmdb_id, media_type, hidden_at),
    )
    return 1


def _merge_season_layout(conn: sqlite3.Connection, tmdb_id: int, media_type: str,
                         layout) -> int:
    """LWW-merge a doc's season_layout {choice, chosen_at} into the
    season_layout table. Returns rows changed. A newer choice wins; a doc
    without one (older clients, or never chosen) changes nothing. Going back
    to automatic is a choice too ("auto"), so it syncs like the others."""
    if not isinstance(layout, dict):
        return 0
    choice, chosen_at = layout.get("choice"), layout.get("chosen_at")
    if not isinstance(choice, str) or not choice or not isinstance(chosen_at, str) or not chosen_at:
        return 0
    chosen_at = normalize_ts(chosen_at)
    local = conn.execute(
        "SELECT chosen_at FROM season_layout WHERE title_id = ? AND type = ?",
        (tmdb_id, media_type),
    ).fetchone()
    if local is not None and chosen_at <= normalize_ts(local["chosen_at"]):
        return 0
    conn.execute(
        "INSERT INTO season_layout (title_id, type, choice, chosen_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(title_id, type) DO UPDATE SET choice = excluded.choice, "
        "chosen_at = excluded.chosen_at",
        (tmdb_id, media_type, choice, chosen_at),
    )
    return 1


def read_counts(result: dict) -> str:
    """", N read, M unchanged" for a full sync's log line (empty when the
    pull didn't run): how many remote docs were downloaded, and how many
    were skipped because they hadn't changed since this PC last read them."""
    if result.get("read") is None:
        return ""
    return f", {result['read']} read, {result.get('skipped', 0)} unchanged"


def record_sync_status(db_path, pending_count: int, last_error: str | None) -> None:
    """Write the single sync_status row (last_sync_at = last_push_at = now)."""
    conn = _conn(db_path)
    try:
        now = _now_sqlite(conn)
        conn.execute("DELETE FROM sync_status")
        conn.execute(
            "INSERT INTO sync_status (last_sync_at, last_push_at, pending_count, "
            "last_error) VALUES (?, ?, ?, ?)",
            (now, now, pending_count, last_error),
        )
        conn.commit()
    finally:
        conn.close()


def _utc_now_sqlite() -> str:
    """Now in UTC, in the SQLite form updated_at uses ('2026-12-18 20:03:02')."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# SQL twin of normalize_ts: pulled rows keep the other PC's updated_at
# verbatim, which can be the doc form ('...T...Z'), and a plain string compare
# of 'T' against ' ' counts a same-day doc-form row as newer.
_NORM_SQL = "replace(replace(updated_at, 'T', ' '), 'Z', '')"


def pending_push_count(db_path, pusher: "ProgressPusher | None" = None) -> int:
    """How many titles have changes on this PC that Drive doesn't have yet.

    It used to count every watch_progress row newer than the last full sync,
    so rows the startup pull brought in from the other PC, and titles the
    30 s pusher or the close sync had already pushed, all showed as pending
    until the next full sync. Now a title counts when:
    - the pusher is waiting to push it, or its last push failed; or
    - it has a row from this device newer than the last full sync that the
      pusher hasn't pushed since (a change from before this launch, say a
      crash before the close sync, or one made without scheduling a push),
      unless Drive is known to have it: a row can carry a time that's still
      to come (watch.newer_than).
    At least as many as the last full sync couldn't push: that sync's time
    is stored as the last push, so the row check misses them.
    """
    keys: set[str] = set()
    pushed_at: dict[str, str] = {}
    if pusher is not None:
        keys |= pusher.pending | pusher.unsynced
        pushed_at = pusher.pushed_at
    conn = _conn(db_path)
    try:
        row = conn.execute("SELECT last_push_at, pending_count FROM sync_status").fetchone()
        last_push = normalize_ts((row[0] if row else None) or "")
        failed = row[1] if row else 0
        rows = conn.execute(
            f"SELECT title_id, type, season, episode, {_NORM_SQL} AS ts "
            f"FROM watch_progress WHERE device = ? AND {_NORM_SQL} > ?",
            (_device_id(conn), last_push),
        ).fetchall()
        on_drive = {r["key"]: _parse_times(r["version"], r["row_times"]) or {}
                    for r in conn.execute("SELECT key, version, row_times FROM remote_seen")
                    } if rows else {}
    finally:
        conn.close()
    for r in rows:
        # A legacy row with no type can't be matched to a push: it stays
        # pending until the next full sync, which records a new last_push_at.
        key = make_key(r["type"], r["title_id"]) if r["type"] else f"?:{r['title_id']}"
        there = on_drive.get(key, {}).get(_watch_name(r["season"], r["episode"]), "")
        if max(pushed_at.get(key, ""), there) < r["ts"]:
            keys.add(key)
    # Not added up: a title can be in both.
    return max(len(keys), failed)


def sync_all_cloud(backend, db_path) -> dict:
    """Pull cloud docs, push the local titles that are newer (or missing
    remotely), record sync status.

    Unchanged titles are not re-pushed: a title is pushed only when its
    remote doc is absent or corrupt (self-heal) or a row here is newer than
    the remote's, or missing there (see _has_newer). A doc that couldn't
    be read (a timeout) isn't pushed this round, and nothing is when the
    listing itself fails: either would write over a doc nobody read. Pushes run in
    parallel; each worker writes the doc already built for its comparison,
    so no title is built twice.

    A doc this version can't merge (storage.doc_problem) is in "error" the
    first time only, so the loop doesn't warn every 5 minutes; the status
    in Settings names it as long as it's there.

    Never raises: per-title failures are recorded in "error" and the loop
    continues (a bad doc or a failed push must not stop the rest). Returns
    {"pushed", "pulled", "error"}.
    """
    errors: list[str] = []
    try:
        pulled = _pull(backend, db_path)
        errors.extend(pulled.errors)
    except Exception as e:
        errors.append(f"pull: {type(e).__name__}: {e}")
        # Nothing was read, so nothing is known about the remote docs:
        # pushing now could overwrite newer progress from the other PC. (It
        # used to push every title here.) The status isn't recorded either:
        # that would count this PC's changes as pushed.
        return {"pushed": 0, "pulled": 0, "error": "; ".join(errors)}
    known_errors = list(pulled.known_errors)

    conn = _conn(db_path)
    try:
        # Only titles with something to sync. One that was just looked at has
        # a row for the offline library, and used to be pushed as well: 124
        # of the 186 docs on the user's Drive (2026-12-23).
        titles = conn.execute(
            "SELECT t.type, t.tmdb_id FROM titles t WHERE t.tmdb_id IS NOT NULL AND ("
            "EXISTS (SELECT 1 FROM watch_progress w WHERE w.title_id = t.tmdb_id AND w.type = t.type) "
            "OR EXISTS (SELECT 1 FROM continue_hidden h WHERE h.title_id = t.tmdb_id AND h.type = t.type) "
            "OR EXISTS (SELECT 1 FROM season_layout s WHERE s.title_id = t.tmdb_id AND s.type = t.type))"
        ).fetchall()
    finally:
        conn.close()

    duplicates = (backend.duplicates() if hasattr(backend, "duplicates") else set()) - pulled.unread
    if duplicates:
        log.info("sync: more than one doc on Drive for %s; merging them",
                 ", ".join(sorted(duplicates)))

    # Select what to push: build each local doc once and compare its rows
    # with the remote's. Missing remote -> push (self-heal).
    to_push: list[tuple[str, dict]] = []
    for t in titles:
        key = make_key(t["type"], t["tmdb_id"])
        if key in pulled.unread:
            continue  # its remote doc wasn't read: try again next round
        local_doc = build_local_doc(db_path, key)
        if local_doc is None:
            continue
        there = pulled.times.get(key)  # None: missing on Drive, or corrupt
        # A duplicate: one write puts everything back in one doc.
        if (there is None or key in duplicates
                or _has_newer(_row_times(local_doc), there)):
            to_push.append((key, local_doc))

    pushed = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {
            pool.submit(_write_doc, backend, db_path, key, doc): key
            for key, doc in to_push
        }
        for fut in as_completed(futures):
            key = futures[fut]
            try:
                fut.result()
                pushed += 1
            except UnreadableDoc as e:
                (errors if e.first else known_errors).append(str(e))
            except Exception as e:
                errors.append(f"push {key}: {type(e).__name__}: {e}")

    error = "; ".join(errors) if errors else None
    record_sync_status(db_path, len(to_push) - pushed,
                       "; ".join(errors + known_errors) or None)
    return {"pushed": pushed, "pulled": pulled.changed, "error": error,
            "read": len(pulled.docs), "skipped": pulled.skipped}


# One full sync at a time (v0.3.0 item 18). The quit/close sync, Sync now and
# the 5-minute loop could otherwise run sync_all_cloud together: the
# per-title locks kept that safe, but every title was pulled and compared
# twice.
_full_sync_lock = threading.Lock()
BUSY = "already syncing"


def run_full_sync(backend, db_path, wait: bool, timeout: float = 20.0) -> dict:
    """sync_all_cloud, but never two at once.

    wait=True (quit/close): wait up to *timeout* for a running sync, then run
    (the one that was running may have missed the latest progress).
    wait=False (Sync now, the loop): return {"error": BUSY} straight away.
    """
    if not _full_sync_lock.acquire(blocking=wait, timeout=timeout if wait else -1):
        return {"pushed": 0, "pulled": 0, "error": BUSY}
    try:
        return sync_all_cloud(backend, db_path)
    finally:
        _full_sync_lock.release()


def startup_pull(backend, db_path, timeout: float = 60.0) -> tuple[int, list[str]]:
    """The pull at launch, run in the background after the backend is up.

    It used to run inside the lifespan, before the backend answered any
    request: the Drive sign-in refresh plus reading every remote doc took
    about 5 s on the dev PC, and the window showed "Starting..." for all
    of it. It holds the full-sync lock, so "Sync now" pressed meanwhile
    reports "already syncing" rather than pulling the same docs twice.
    Returns (rows_changed, errors).
    """
    if not _full_sync_lock.acquire(timeout=timeout):
        return 0, [BUSY]
    try:
        changed, errors, _docs = pull(backend, db_path)
        return changed, errors
    finally:
        _full_sync_lock.release()


# Below the frontend's quit timeout (QUIT_SYNC_TIMEOUT_MS, 15 s in quit.js):
# the backend must answer before the frontend gives up, or a quit during a
# slow loop sync reads as a failure in the log (review 2026-12-08 §6).
LEAVE_SYNC_WAIT_S = 10.0
# The whole quit sync, the wait above included: 2 s under the frontend's
# 15 s for the request itself.
LEAVE_SYNC_BUDGET_S = 13.0
# Each Drive request made while closing gives up after this long, with no
# retry (the full sync allows 15 s and retries a read). Creating the new
# doc takes two requests, so a title is started only with at least twice
# this left (DriveBackend.write_title).
QUIT_HTTP_TIMEOUT_S = 3.0
# The lifespan's own flush at shutdown: the shell kills the backend 5 s
# after asking it to stop (GRACEFUL_STOP in lib.rs).
SHUTDOWN_FLUSH_BUDGET_S = 4.0
SHUTDOWN_HTTP_TIMEOUT_S = 1.5


async def leave_sync(pusher, timeout: float = LEAVE_SYNC_WAIT_S) -> dict:
    """The sync when leaving the app (power button or the window's X).

    Pushes only what changed on this PC: the pusher's pending keys plus any
    whose push failed. No pull (nothing is shown afterwards, and the next
    launch pulls) and no push of untouched titles (a whole-doc push of a
    title the other PC changed since our last pull would overwrite that
    newer progress). A running full sync is waited for first so it isn't
    cut off mid-write; it holds the lock while the flush runs so the loop
    can't start another. Returns {"pushed", "pulled", "error", "seconds"}.
    """
    start = time.monotonic()
    got = await asyncio.to_thread(_full_sync_lock.acquire, True, timeout)
    try:
        left_s = LEAVE_SYNC_BUDGET_S - (time.monotonic() - start)
        pushed = (await pusher.flush(budget_s=left_s,
                                     timeout_s=QUIT_HTTP_TIMEOUT_S)
                  if pusher is not None else 0)
    finally:
        if got:
            _full_sync_lock.release()
    left = len(pusher.unsynced) if pusher is not None else 0
    return {
        "pushed": pushed, "pulled": 0,
        "error": f"{left} title(s) not pushed" if left else None,
        "seconds": round(time.monotonic() - start, 2),
    }


# --- Progress push (P-M3b) --------------------------------------------------
# Debounced per-title cloud push: local progress changes schedule a write of
# that title's doc after a quiet period. One write per title per burst keeps
# cloud load flat during a long viewing session.


def push_key_for(db_path, tmdb_id: int, media_type: str | None = None,
                 season: int | None = None,
                 episode: int | None = None) -> str | None:
    """make_key for a local title, None when the title row is absent."""
    conn = _conn(db_path)
    try:
        media_type = resolve_type(conn, tmdb_id, media_type, season, episode)
        row = conn.execute(
            "SELECT type FROM titles WHERE tmdb_id = ? AND type = ?",
            (tmdb_id, media_type),
        ).fetchone()
        if row is None:
            return None
        return make_key(row["type"], tmdb_id)
    finally:
        conn.close()


class ProgressPusher:
    """Debounced per-title cloud push.

    Local progress changes (play position, mark-watched) schedule a push of
    that title's doc after delay_s; a further change resets the timer, so a
    long viewing session produces one write per title per quiet period.

    The event loop is captured at init (lifespan startup, where a loop is
    running) so schedule() can be called from FastAPI's sync thread pool.

    *make_backend* is a factory, not a backend: a backend holds an access
    token that expires ~1h, while the pusher lives for the app's lifetime,
    so it must get a fresh backend per push (the factory also refreshes the
    token). A factory that returns None (Drive not connected) makes fire and
    flush no-ops. *make_quick_backend(timeout_s)* builds the backend for a
    flush with a time budget (closing the app): short request timeouts and
    no retry. Without it, make_backend is used.
    """
    def __init__(
        self, db_path, make_backend: Callable[[], StorageBackend | None],
        delay_s: float = 30.0,
        make_quick_backend: Callable[[float], StorageBackend | None] | None = None,
    ):
        self._db_path = db_path
        self._make_backend = make_backend
        self._make_quick_backend = make_quick_backend
        self._delay_s = delay_s
        self._loop = asyncio.get_running_loop()
        self._timers: dict[str, asyncio.TimerHandle] = {}
        self._pending: set[str] = set()
        # Keys whose push failed or was skipped (Drive not connected): flush
        # retries them, so closing the app pushes everything changed here.
        self._unsynced: set[str] = set()
        # key -> when its last successful push started (UTC, SQLite form).
        # pending_push_count uses it so a title pushed since the last full
        # sync doesn't count as pending.
        self._pushed_at: dict[str, str] = {}
        self._inflight: set[asyncio.Task] = set()

    def schedule(self, key: str) -> None:
        old = self._timers.pop(key, None)
        if old is not None:
            old.cancel()
        self._pending.add(key)
        # Thread-safe: sync endpoints run in a pool; the timer must be
        # created on the main loop.
        self._loop.call_soon_threadsafe(self._set_timer, key)

    def _set_timer(self, key: str) -> None:
        # Two schedule() calls can queue two _set_timer callbacks before
        # either runs (no await between them); cancel the predecessor so
        # only the latest timer survives and fires once.
        old = self._timers.get(key)
        if old is not None:
            old.cancel()
        self._timers[key] = self._loop.call_later(
            self._delay_s, self._fire, key
        )

    def _fire(self, key: str) -> None:
        self._timers.pop(key, None)
        self._pending.discard(key)
        # The push is blocking network I/O (token refresh, Drive create +
        # delete). _fire runs on the event loop thread (call_later), so doing
        # it inline froze every request for a second or more each time a
        # push fired. Run it in a worker thread and keep a handle so flush()
        # can wait for it at shutdown.
        task = self._loop.create_task(asyncio.to_thread(self._push_keys, [key]))
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)

    def _push_keys(self, keys: list[str], deadline: float | None = None,
                   timeout_s: float | None = None) -> int:
        """Push *keys* with one fresh backend; returns how many were written.

        Runs in a worker thread, the keys in parallel (the backend's client
        is shared across threads, as in sync_all_cloud). A failure is logged
        and the key kept for the next flush; one bad title must not stop the
        rest. The next full sync also reconciles it.

        With a *deadline* (closing the app) the backend is the quick one
        (*timeout_s*), and a title whose write can't finish in time isn't
        started: it stays unsynced, so the next full sync pushes it.
        """
        if not keys:
            return 0
        try:
            if timeout_s is not None and self._make_quick_backend is not None:
                backend = self._make_quick_backend(timeout_s)
            else:
                backend = self._make_backend()
        except Exception as e:
            # Nobody waits for a debounced push, so this was lost, and the
            # titles with it: nothing here showed them as pending.
            log.warning("push of %s failed: %s: %s", ", ".join(keys), type(e).__name__, e)
            backend = None
        if backend is None:
            # Not connected: keep the keys so a flush after reconnecting
            # (or the next full sync) still pushes them.
            self._unsynced.update(keys)
            return 0

        def one(key: str) -> bool:
            if deadline is not None and time.monotonic() >= deadline:
                self._unsynced.add(key)
                return False
            # Stamped before the doc is built: a change made during the push
            # is newer than the stamp, so it still counts as pending (and its
            # own schedule() pushes it again).
            started = _utc_now_sqlite()
            try:
                written = push_title(backend, self._db_path, key, deadline)
            except WriteSkipped:
                self._unsynced.add(key)
                return False
            except UnreadableDoc as e:
                (log.warning if e.first else log.debug)("push %s", e)
                self._unsynced.add(key)
                return False
            except Exception as e:
                log.warning("push %s failed: %s", key, e)
                self._unsynced.add(key)
                return False
            self._unsynced.discard(key)
            if written:
                self._pushed_at[key] = started
            return written

        if len(keys) == 1:
            return int(one(keys[0]))
        with ThreadPoolExecutor(max_workers=min(8, len(keys))) as pool:
            return sum(pool.map(one, keys))

    @property
    def pending(self) -> set[str]:
        return set(self._pending)

    @property
    def unsynced(self) -> set[str]:
        return set(self._unsynced)

    @property
    def pushed_at(self) -> dict[str, str]:
        return dict(self._pushed_at)

    async def flush(self, budget_s: float | None = None,
                    timeout_s: float | None = None) -> int:
        """Cancel timers and push all pending keys now, plus any whose
        earlier push failed (used when leaving the app and on shutdown).

        With *budget_s*, everything here (waiting for running pushes
        included) aims to end within that many seconds: Drive requests give
        up after *timeout_s*, and a title is only started when its write can
        finish in time. What isn't pushed stays in unsynced."""
        deadline = (time.monotonic() + budget_s) if budget_s is not None else None
        for t in list(self._timers.values()):
            t.cancel()
        self._timers.clear()
        keys = sorted(self._pending | self._unsynced)
        self._pending.clear()
        # Pushes already running finish first, so shutdown doesn't cut one
        # off between Drive's create and delete. With a budget, the wait is
        # capped: such a push uses the full sync's timeouts.
        if self._inflight:
            if deadline is None:
                await asyncio.gather(*list(self._inflight), return_exceptions=True)
            else:
                await asyncio.wait(list(self._inflight),
                                   timeout=max(0.0, deadline - time.monotonic()))
        if not keys:
            return 0
        if deadline is not None and time.monotonic() >= deadline:
            self._unsynced.update(keys)
            return 0
        return await asyncio.to_thread(self._push_keys, keys, deadline, timeout_s)
