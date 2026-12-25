"""Local watch progress - the source of truth.

The local SQLite DB owns watch progress and works fully offline. Trakt sync
(P5) is a best-effort overlay on top of this.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from app.title_identity import resolve_type


def _conn(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def _lock_for_write(conn: sqlite3.Connection) -> None:
    """Take the DB's write lock now, before looking for the row.

    The table has no unique key, so two saves of the same new title at once
    (the playback watcher and /play/progress when quitting, say) could both
    find no row and both insert one. Now the second waits, then updates the
    first one's row."""
    conn.execute("BEGIN IMMEDIATE")


def _device_id(conn: sqlite3.Connection) -> str:
    """This machine's device_id: configured value, else the Windows
    username, else 'default'."""
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'device_id'"
    ).fetchone()
    if row and row[0]:
        return row[0]
    return os.environ.get("USERNAME", "default")


def newer_than(column: str) -> str:
    """SQL for the time of a save that changes a row: now, but at least one
    second after the time in *column*. The newest time wins in sync, so
    after a PC whose clock ran ahead, a plain "now" lost to its row until
    that date came."""
    return f"MAX(datetime('now'), COALESCE(datetime({column}, '+1 second'), ''))"


def upsert_progress(
    db_path: str | Path,
    title_id: int,
    position_ms: int,
    duration_ms: int,
    completed: bool = False,
    season: int | None = None,
    episode: int | None = None,
    media_type: str | None = None,
    restart: bool = False,
) -> dict:
    """Insert or update the watch_progress row for a title (or episode).

    completed only goes up (a seek back below the threshold mustn't
    un-watch it), except with restart: a rewatch of something watched has
    got going (PlaybackWatcher), so it's in progress again until it reaches
    the end; completed_at keeps the last time it was finished."""
    conn = _conn(db_path)
    try:
        _lock_for_write(conn)
        media_type = resolve_type(conn, title_id, media_type, season, episode)
        # Local observations are always this machine's id; a cloud pull can
        # overwrite device later (LWW), and the next local write re-stamps.
        device = _device_id(conn)
        row = conn.execute(
            "SELECT id FROM watch_progress WHERE title_id = ? AND type = ? "
            "AND season IS ? AND episode IS ?",
            (title_id, media_type, season, episode),
        ).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO watch_progress "
                "(title_id, type, season, episode, position_ms, duration_ms, "
                " completed, completed_at, updated_at, device) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, "
                " CASE WHEN ? THEN datetime('now') ELSE NULL END, "
                " datetime('now'), ?)",
                (
                    title_id, media_type, season, episode, position_ms,
                    duration_ms, 1 if completed else 0, 1 if completed else 0,
                    device,
                ),
            )
            new_id = cur.lastrowid
        else:
            new_id = row["id"]
            completed_flag = 1 if completed else 0
            conn.execute(
                # completed is monotonic: a seek-back below the threshold must
                # not un-complete an already-watched title (restart aside).
                "UPDATE watch_progress SET position_ms = ?, duration_ms = ?, "
                + ("completed = ?, " if restart else "completed = MAX(completed, ?), ") +
                "completed_at = CASE WHEN completed = 0 AND ? = 1 "
                "THEN datetime('now') ELSE completed_at END, "
                f"device = ?, updated_at = {newer_than('updated_at')} WHERE id = ?",
                (
                    position_ms, duration_ms, completed_flag,
                    completed_flag, device, new_id,
                ),
            )
        conn.commit()
        result = get_progress(db_path, title_id, season=season, episode=episode,
                              media_type=media_type)
        assert result is not None
        return result
    finally:
        conn.close()


def get_progress(
    db_path: str | Path,
    title_id: int,
    season: int | None = None,
    episode: int | None = None,
    media_type: str | None = None,
) -> dict | None:
    """Fetch the watch_progress row for a title (or episode), if any."""
    conn = _conn(db_path)
    try:
        media_type = resolve_type(conn, title_id, media_type, season, episode)
        row = conn.execute(
            "SELECT * FROM watch_progress WHERE title_id = ? AND type = ? "
            "AND season IS ? AND episode IS ?",
            (title_id, media_type, season, episode),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def upsert_complete(
    db_path: str | Path,
    title_id: int,
    season: int | None = None,
    episode: int | None = None,
    media_type: str | None = None,
) -> dict:
    """Mark a title (or episode) as watched, preserving any saved position.

    Backs manual "mark as watched" (a movie, one episode, or every episode
    in a season). A new row starts at 0/0; an existing row keeps its
    position_ms/duration_ms and only gains completed/completed_at.
    """
    conn = _conn(db_path)
    try:
        _lock_for_write(conn)
        media_type = resolve_type(conn, title_id, media_type, season, episode)
        # Local observation: always this machine's id (see upsert_progress).
        device = _device_id(conn)
        row = conn.execute(
            "SELECT id FROM watch_progress WHERE title_id = ? AND type = ? "
            "AND season IS ? AND episode IS ?",
            (title_id, media_type, season, episode),
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO watch_progress "
                "(title_id, type, season, episode, position_ms, duration_ms, "
                " completed, completed_at, updated_at, device) "
                "VALUES (?, ?, ?, ?, 0, 0, 1, datetime('now'), datetime('now'), ?)",
                (title_id, media_type, season, episode, device),
            )
        else:
            # Re-marking something already watched keeps its watch date
            # (Continue Watching orders by it).
            conn.execute(
                "UPDATE watch_progress SET "
                "completed_at = CASE WHEN completed = 1 AND COALESCE(completed_at, '') != '' "
                "THEN completed_at ELSE datetime('now') END, "
                "completed = 1, device = ?, "
                f"updated_at = {newer_than('updated_at')} WHERE id = ?",
                (device, row["id"]),
            )
        conn.commit()
        result = get_progress(db_path, title_id, season=season, episode=episode,
                              media_type=media_type)
        assert result is not None
        return result
    finally:
        conn.close()


def upsert_uncomplete(
    db_path: str | Path,
    title_id: int,
    season: int | None = None,
    episode: int | None = None,
    media_type: str | None = None,
) -> bool:
    """Mark a title (or episode) as not watched: clears completed and the
    saved position, so it reads as never started.

    The row is kept, not deleted, with a newer updated_at: cloud sync merges
    rows last-write-wins and never deletes, so a deleted row would come back
    from another device's doc, while a newer "unwatched" row wins there too.
    Returns False when there was no row (nothing to unmark).
    """
    conn = _conn(db_path)
    try:
        media_type = resolve_type(conn, title_id, media_type, season, episode)
        device = _device_id(conn)
        cur = conn.execute(
            "UPDATE watch_progress SET completed = 0, completed_at = NULL, "
            f"position_ms = 0, device = ?, updated_at = {newer_than('updated_at')} "
            "WHERE title_id = ? AND type = ? AND season IS ? AND episode IS ?",
            (device, title_id, media_type, season, episode),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
