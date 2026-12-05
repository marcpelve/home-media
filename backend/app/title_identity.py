"""Guards against TMDB id collisions between movies and TV shows.

TMDB numbers movies and TV shows separately, so one id can be two titles:
tv 79744 is The Rookie, movie 79744 is Susanna tutta panna (1957). The local
`titles` table (and watch_progress.title_id) is keyed by tmdb_id alone, so a
movie lookup or a synced `movie:<id>` doc used to overwrite a TV title with
the movie's name and type, and the next sync spread it to other machines.

Until the DB is keyed by (tmdb_id, type) (review backlog §1.6), every write
that could change a title's type goes through `should_keep_local_type`:

- same type, or no incoming type: no conflict, the write goes ahead;
- the title's watch history shows which type is right (episode rows = tv,
  only whole-title rows = movie): that type wins, which also repairs a row
  that was already flipped;
- no watch history to go on: the existing row wins, so browsing the other
  title can't flip it back and forth.
"""

from __future__ import annotations

import logging
import sqlite3

log = logging.getLogger("app.title_identity")


def evidence_type(conn: sqlite3.Connection, tmdb_id: int) -> str | None:
    """'tv' or 'movie' as shown by the title's watch rows, None if it has none."""
    rows = conn.execute(
        "SELECT season, episode FROM watch_progress WHERE title_id = ?",
        (tmdb_id,),
    ).fetchall()
    if not rows:
        return None
    if any(r[0] is not None or r[1] is not None for r in rows):
        return "tv"
    return "movie"


def should_keep_local_type(
    conn: sqlite3.Connection,
    tmdb_id: int,
    local_type: str | None,
    incoming_type: str | None,
) -> bool:
    """True when a write of `incoming_type` must not replace this title row."""
    if not incoming_type or not local_type or incoming_type == local_type:
        return False
    evidence = evidence_type(conn, tmdb_id)
    keep = evidence != incoming_type
    log.info(
        "tmdb id %s type conflict: local %s, incoming %s, watch history says "
        "%s -> %s", tmdb_id, local_type, incoming_type, evidence,
        "keeping local" if keep else "accepting incoming",
    )
    return keep


def repair_title_types(db_path: str) -> int:
    """Fix titles stored as 'movie' that have episode watch rows. Returns count.

    Only the type is corrected: the next typed TMDB lookup (opening the title,
    or hovering its card) rewrites the name, overview and artwork.
    """
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.execute(
            "UPDATE titles SET type = 'tv' WHERE type = 'movie' AND tmdb_id IN "
            "(SELECT title_id FROM watch_progress "
            " WHERE season IS NOT NULL OR episode IS NOT NULL)"
        )
        conn.commit()
        if cur.rowcount:
            log.warning("repaired %d title(s) stored as movie but watched as "
                        "tv (TMDB id collision)", cur.rowcount)
        return cur.rowcount
    finally:
        conn.close()
