"""Offline local-library service.

Builds the browsable library straight from the local DB (downloads,
watch_progress, titles) so it works with no internet. The tmdb_cache and the
poster disk cache are used only as best-effort enrichment, never as the
source of truth.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from app import seasons
from app.db import get_db
from app.title_identity import resolve_type


def _year_from_meta(meta: dict) -> int | None:
    date = meta.get("release_date") or meta.get("first_air_date")
    if date and len(date) >= 4 and date[:4].isdigit():
        return int(date[:4])
    return None


def _cached_details(conn, tmdb_id: int, media_type: str | None) -> dict | None:
    """A title's TMDB details from tmdb_cache, whatever their age, with
    "_type" added. Both types are tried when media_type is unknown (movie
    first); with media_type only that type's payload counts (movie and tv
    ids collide).

    TmdbClient caches details under "movie/{id}" and "tv/{id}"
    (_details_with_imdb). The offline lookup used to read
    "tv/{id}?append_to=external_ids", which nothing writes, so a show with
    no titles row got no name or poster; both lookups share this now."""
    types = [media_type] if media_type in ("movie", "tv") else ["movie", "tv"]
    for t in types:
        try:
            row = conn.execute("SELECT payload FROM tmdb_cache WHERE path = ?",
                               (f"{t}/{tmdb_id}",)).fetchone()
            if row is None:
                continue
            data = json.loads(row[0])
        except (sqlite3.Error, ValueError, TypeError):
            continue
        if isinstance(data, dict):
            data["_type"] = t
            return data
    return None


def _cached_title_meta(db_path: str, tmdb_id: int,
                       media_type: str | None = None) -> dict | None:
    """Best-effort: read title details from tmdb_cache, ignoring TTL.

    Used only when no durable titles row exists, so a stale-but-present
    payload is better than nothing while offline.
    """
    conn = sqlite3.connect(db_path)
    try:
        return _cached_details(conn, tmdb_id, media_type)
    finally:
        conn.close()


def _meta_for(db_path: str, tmdb_id: int, title_row,
              media_type: str | None = None) -> dict:
    """Resolve title metadata: durable titles row > tmdb_cache > guess."""
    if title_row is not None:
        return {
            "tmdb_id": tmdb_id,
            "type": title_row["type"],
            "title": title_row["title"],
            "year": title_row["year"],
            "poster_path": title_row["poster_path"],
            "overview": title_row["overview"],
        }
    cached = _cached_title_meta(db_path, tmdb_id, media_type)
    if cached is not None:
        return {
            "tmdb_id": tmdb_id,
            "type": cached.get("_type"),
            "title": cached.get("title") or cached.get("name"),
            "year": _year_from_meta(cached),
            "poster_path": cached.get("poster_path"),
            "overview": cached.get("overview"),
        }
    return {
        "tmdb_id": tmdb_id,
        "type": media_type,
        "title": None,
        "year": None,
        "poster_path": None,
        "overview": None,
    }


def _name_from_files(files: list[dict]) -> str | None:
    """Derive a readable name from the first local file's stem."""
    for f in files:
        stem = Path(f["file_path"]).stem
        if stem:
            return stem
    return None


def _device_id(conn: sqlite3.Connection) -> str:
    """This machine's device_id: configured value, else the Windows
    username, else 'default'."""
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'device_id'"
    ).fetchone()
    if row and row[0]:
        return row[0]
    return os.environ.get("USERNAME", "default")


def _cached_is_anime(conn, tmdb_id: int, media_type: str | None) -> bool:
    """seasons.is_anime on the cached TMDB details, whatever their age."""
    if media_type not in ("movie", "tv"):
        return False
    details = _cached_details(conn, tmdb_id, media_type)
    return details is not None and seasons.is_anime(details)


def build_library(db_path: str) -> dict:
    """Return the local library, grouped by title, from the DB only.

    Each title carries its local files (with playable file_path), per-episode
    watch state, and best-effort metadata. Works fully offline.
    """
    conn = get_db(db_path)
    try:
        # Local files: finished downloads whose file still exists on disk,
        # keyed by (tmdb_id, type) -- a movie and a show can share an id.
        files: dict[tuple, list[dict]] = {}
        for r in conn.execute(
            "SELECT title_id, type, season, episode, file_path, display_season, "
            "display_episode FROM downloads WHERE status='done'"
        ):
            fp = r["file_path"]
            if fp and Path(fp).exists():
                files.setdefault((r["title_id"], r["type"]), []).append(
                    {"season": r["season"], "episode": r["episode"],
                     "file_path": fp, "display_season": r["display_season"],
                     "display_episode": r["display_episode"]}
                )
        # Watch progress grouped by (tmdb_id, type).
        progress: dict[tuple, list] = {}
        for r in conn.execute(
            "SELECT title_id, type, season, episode, position_ms, duration_ms, "
            "completed, updated_at FROM watch_progress"
        ):
            progress.setdefault((r["title_id"], r["type"]), []).append(r)
        # Durable title metadata keyed by (tmdb_id, type).
        titles = {}
        for r in conn.execute(
            "SELECT tmdb_id, type, title, year, poster_path, overview FROM titles"
        ):
            titles[(r["tmdb_id"], r["type"])] = r
        # Anime or not (the Anime tab, v0.4.2), from the TMDB details cached
        # when the title's page was opened. Stale rows are fine: genre and
        # language don't change. No cached details: not anime, until opened.
        anime = {key: _cached_is_anime(conn, *key) for key in files}
    finally:
        conn.close()

    # Only titles with at least one local file belong in the library. A title
    # that was merely viewed (metadata upserted) but not downloaded is excluded.
    out = []
    for key in sorted(files, key=lambda k: (k[0], k[1] or "")):
        tid, dl_type = key
        meta = _meta_for(db_path, tid, titles.get(key), dl_type)
        local_files = files[key]
        title_progress = progress.get(key, [])

        # Per-episode list (TV): one entry per local file, with watch state
        # matched by (season, episode): episode numbers repeat every season.
        # A file whose season is unknown (downloaded before seasons were
        # stored) falls back to the episode number alone.
        episodes = []
        for f in sorted(local_files, key=lambda f: (
                f["season"] is None, f["season"] or 0, f["episode"] or 0)):
            ep_num = f["episode"]
            season = f["season"]
            match = next(
                (pr for pr in title_progress
                 if pr["episode"] == ep_num
                 and (season is None or pr["season"] == season)),
                None,
            )
            episodes.append({
                "season": season,
                "episode": ep_num,
                "display_season": f["display_season"],
                "display_episode": f["display_episode"],
                "file_path": f["file_path"],
                "completed": bool(match["completed"]) if match else False,
                "position_ms": match["position_ms"] if match else 0,
                "duration_ms": match["duration_ms"] if match else 0,
            })

        # Overall watch state (movie, or the most recent progress row).
        overall = max(title_progress, key=lambda pr: pr["updated_at"]) if title_progress else None

        type_ = dl_type or meta["type"]
        if type_ is None:
            type_ = "tv" if any(f["episode"] is not None for f in local_files) else "movie"
        name = meta["title"] or _name_from_files(local_files) or f"#{tid}"

        out.append({
            "tmdb_id": tid,
            "type": type_,
            "title": name,
            "year": meta["year"],
            "poster": (f"/tmdb/poster/{tid}?size=w342&type={type_}"
                       if meta["poster_path"] else None),
            "overview": meta["overview"],
            "anime": anime.get(key, False),
            "file_count": len(local_files),
            "episodes": episodes,
            "watch": {
                "position_ms": overall["position_ms"],
                "duration_ms": overall["duration_ms"],
                "completed": bool(overall["completed"]),
            } if overall else None,
        })
    return {"titles": out}


def local_file_for(
    db_path: str, tmdb_id: int, season: int | None = None, episode: int | None = None,
    media_type: str | None = None,
) -> str | None:
    """Resolve the local file_path for a title (movie) or episode (TV).

    Episodes match on (season, episode). A download whose season is unknown
    (stored before seasons were) only counts when it is the only file for
    that episode number, so S2E1 never plays S1E1's file.
    """
    conn = get_db(db_path)
    try:
        media_type = resolve_type(conn, tmdb_id, media_type, season, episode)
        if episode is not None:
            row = None
            if season is not None:
                row = conn.execute(
                    "SELECT file_path FROM downloads WHERE status='done' "
                    "AND title_id=? AND type=? AND season=? AND episode=?",
                    (tmdb_id, media_type, season, episode),
                ).fetchone()
            if row is None:
                rows = conn.execute(
                    "SELECT file_path, season FROM downloads WHERE status='done' "
                    "AND title_id=? AND type=? AND episode=?",
                    (tmdb_id, media_type, episode),
                ).fetchall()
                if season is not None:
                    rows = [r for r in rows if r["season"] is None]
                row = rows[0] if len(rows) == 1 else None
        else:
            row = conn.execute(
                "SELECT file_path FROM downloads "
                "WHERE status='done' AND title_id=? AND type=? AND episode IS NULL",
                (tmdb_id, media_type),
            ).fetchone()
        if row is None:
            return None
        fp = row["file_path"]
        return fp if (fp and Path(fp).exists()) else None
    finally:
        conn.close()


def local_poster_path(db_path: str, tmdb_id: int,
                      media_type: str | None = None) -> str | None:
    """Return the durable poster_path for a title, if stored locally.

    With media_type, only a row of that type counts, so a movie card never
    gets the poster of the TV show that shares its TMDB id (and vice versa).
    """
    conn = get_db(db_path)
    try:
        row = conn.execute(
            "SELECT poster_path FROM titles WHERE tmdb_id=? AND poster_path IS NOT NULL"
            " AND (? IS NULL OR type = ?)",
            (tmdb_id, media_type, media_type),
        ).fetchone()
        return row["poster_path"] if row is not None else None
    finally:
        conn.close()


def upsert_title(db_path: str, tmdb_id: int, meta: dict) -> int:
    """Persist durable title metadata. Returns the local titles.id.

    updated_at moves only when something changed: it decides what sync
    pushes, and this runs for every title whose card gets the focus. It used
    to be stamped each time, so scrolling through Home uploaded those titles
    to Drive (review 2026-12-23)."""
    # _type is our authoritative media type ("movie"/"tv", set by the client);
    # TMDB's own "type" field is the TV content type ("Scripted", "Animated",
    # ...) and would fail the CHECK constraint if used.
    hint = meta.get("_type") or meta.get("type")
    title = meta.get("title") or meta.get("name")
    year = _year_from_meta(meta)
    conn = get_db(db_path)
    try:
        # (tmdb_id, type) is the identity: movie 79744 and tv 79744 are two
        # rows, so a lookup of one never touches the other.
        type_ = resolve_type(conn, tmdb_id, hint)
        row = conn.execute(
            "SELECT id, title, year, poster_path, backdrop_path, overview "
            "FROM titles WHERE tmdb_id=? AND type=?", (tmdb_id, type_)
        ).fetchone()
        if row is None:
            # INSERT-only device stamping: a fresh title is this machine's;
            # the UPDATE path leaves device alone because the LWW merge owns
            # it for existing titles (a cloud pull may have set it).
            device = _device_id(conn)
            cur = conn.execute(
                "INSERT INTO titles "
                "(tmdb_id, imdb_id, type, title, year, poster_path, backdrop_path, "
                " overview, runtime, device, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,datetime('now'))",
                (
                    tmdb_id,
                    meta.get("imdb_id") or (meta.get("external_ids") or {}).get("imdb_id"),
                    type_,
                    title,
                    year,
                    meta.get("poster_path"),
                    meta.get("backdrop_path"),
                    meta.get("overview"),
                    meta.get("runtime"),
                    device,
                ),
            )
            new_id = cur.lastrowid
            assert new_id is not None
            conn.commit()
            return new_id
        new = {"title": title, "year": year, "poster_path": meta.get("poster_path"),
               "backdrop_path": meta.get("backdrop_path"), "overview": meta.get("overview")}
        # A field TMDB left out keeps what's stored.
        changed = {k: v for k, v in new.items() if v is not None and v != row[k]}
        if changed:
            conn.execute(
                f"UPDATE titles SET {', '.join(f'{k}=?' for k in changed)}, "
                "updated_at=datetime('now') WHERE id=?",
                (*changed.values(), row["id"]),
            )
            conn.commit()
        return row["id"]
    finally:
        conn.close()
