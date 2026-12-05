"""Which title a TMDB id means: (tmdb_id, type) is the identity.

TMDB numbers movies and TV shows separately, so one id can be two titles:
tv 79744 is The Rookie, movie 79744 is Susanna tutta panna (1957). The DB
keys titles, watch_progress and downloads by (tmdb_id, type) (migration in
db._migrate_type_identity), and every API takes the type alongside the id.

`resolve_type` fills in the type when a caller doesn't send one (an older
frontend, or a request that only has an id): episode numbers mean tv, then
whatever the DB already knows the id as if that's unambiguous, else movie.
"""

from __future__ import annotations

import sqlite3

TYPES = ("movie", "tv")


def resolve_type(
    conn: sqlite3.Connection,
    tmdb_id: int,
    hint: str | None = None,
    season: int | None = None,
    episode: int | None = None,
) -> str:
    """The media type for tmdb_id: the hint when valid, else inferred."""
    if hint in TYPES:
        return hint
    if season is not None or episode is not None:
        return "tv"
    for sql in (
        "SELECT DISTINCT type FROM titles WHERE tmdb_id = ?",
        "SELECT DISTINCT type FROM watch_progress WHERE title_id = ? "
        "AND type IS NOT NULL",
    ):
        types = [r[0] for r in conn.execute(sql, (tmdb_id,)).fetchall()]
        if len(types) == 1 and types[0] in TYPES:
            return types[0]
    return "movie"


def resolve_type_db(db_path: str, tmdb_id: int, hint: str | None = None,
                    season: int | None = None,
                    episode: int | None = None) -> str:
    """resolve_type on its own connection."""
    if hint in TYPES:
        return hint
    conn = sqlite3.connect(db_path)
    try:
        return resolve_type(conn, tmdb_id, hint, season, episode)
    finally:
        conn.close()
