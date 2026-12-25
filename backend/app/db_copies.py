"""A small copy of the database every day, and putting it back.

Google Drive has the watch history. The settings, the keys, the sign-ins and
the list of downloads are only in the database file, and without a readable one
the app didn't start at all.

- daily(): one copy a day in backups/ next to the database, the newest KEEP of
  them. Without the TMDB cache (nearly all of the file, and it fills itself
  again) and without remote_seen: a copy that is put back then reads every doc
  on Drive again, and gets what was watched since. The copies hold the same
  keys as the database: never share them.
- repair(): at start, before anything opens the database. A missing or damaged
  one is replaced; the damaged files are moved aside, never deleted.

Going back by hand: close the app, and move home_media.db and its -wal and -shm
files somewhere else, all three. The next start puts the newest copy back. Never
put a copy next to an old -wal: SQLite would mix the two.
"""

import logging
import os
import re
import shutil
import sqlite3
import time
from datetime import date
from pathlib import Path

from app.hdr import MARKER as HDR_MARKER

log = logging.getLogger("app.db_copies")

KEEP = 14
LEFT_OUT = ("tmdb_cache", "remote_seen")

# What integrity_check says about a row that breaks a rule of its table. The file
# itself is fine then: older versions of the app wrote such rows.
_ONLY_A_RULE = re.compile(
    r"(NULL|NUMERIC|TEXT|INT|REAL|BLOB|non-\w+) value (missing )?(in|from) |"
    r"CHECK constraint failed in |non-unique entry in index ")


class Damaged(sqlite3.DatabaseError):
    """integrity_check found the file damaged."""


def _means_damage(e: sqlite3.Error) -> bool:
    """Not for a locked database, a full disk or a read-only file: the
    database may be fine then, and replacing it would lose what's in it."""
    code = getattr(e, "sqlite_errorcode", None)
    return isinstance(e, Damaged) or (
        code is not None and code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB))


def _check(conn: sqlite3.Connection, table: str = "") -> None:
    """The whole main database, or one table of src. Not quick_check: that
    doesn't see an index that no longer fits its table."""
    found = [line for (line,) in conn.execute(
                 f"PRAGMA src.integrity_check('{table}')" if table else "PRAGMA integrity_check")
             if line != "ok" and not _ONLY_A_RULE.match(line)]
    if found:
        raise Damaged(found[0])


def folder(db_path) -> Path:
    return Path(db_path).with_name("backups")


def copies(db_path) -> list[Path]:
    """Newest first."""
    return sorted(folder(db_path).glob("home_media-????-??-??.db"), reverse=True)


def _write_copy(db: Path, out: Path) -> int:
    """Write what's in *db* to *out*, and return how many watch rows it has.

    Table by table, so a damaged TMDB cache doesn't matter. Raises when
    anything else can't be read. Written under a temporary name first, so
    *out* is never half a copy."""
    tmp = out.with_name(out.name + ".tmp")
    tmp.unlink(missing_ok=True)
    conn = sqlite3.connect(str(tmp), isolation_level=None)
    try:
        conn.execute("ATTACH ? AS src", (str(db),))
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute("BEGIN")  # one moment of the database, also while it's in use
        made = conn.execute(
            "SELECT type, name, tbl_name, sql FROM src.sqlite_master "
            "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'").fetchall()
        made = [m for m in made if m[2] not in LEFT_OUT]
        for kind, name, _, sql in made:
            if kind == "table":
                _check(conn, name)
                conn.execute(sql)
                conn.execute(f'INSERT INTO main."{name}" SELECT * FROM src."{name}"')
        for kind, _, _, sql in made:
            if kind != "table":
                conn.execute(sql)
        rows = conn.execute("SELECT COUNT(*) FROM main.watch_progress").fetchone()[0]
        conn.execute("COMMIT")
        conn.execute("DETACH src")
        _check(conn)
        conn.close()
        os.replace(tmp, out)
        return rows
    except BaseException:
        conn.close()
        tmp.unlink(missing_ok=True)
        raise


def daily(db_path, today: date | None = None) -> Path | None:
    """Make today's copy. None when it's there already, or when the database
    has no watch history while older copies do: it must not push those out."""
    out = folder(db_path) / f"home_media-{today or date.today():%Y-%m-%d}.db"
    if out.exists():
        return None
    older = copies(db_path)
    out.parent.mkdir(exist_ok=True)
    began = time.monotonic()
    rows = _write_copy(Path(db_path), out)
    if not rows and older:
        out.unlink()
        log.warning("daily copy: the database has no watch history, so the older copies stay as they are")
        return None
    with sqlite3.connect(str(out)) as conn:
        # Says that a display was switched to HDR just now, not some other day.
        conn.execute("DELETE FROM settings WHERE key = ?", (HDR_MARKER,))
    conn.close()
    for old in copies(db_path)[KEEP:]:
        old.unlink(missing_ok=True)
    log.info("daily copy: %s, %d watch rows, %d KB, %.0f ms", out.name, rows,
             out.stat().st_size // 1024, (time.monotonic() - began) * 1000)
    return out


def _problem(db: Path) -> tuple[str, str] | None:
    """("missing" | "damaged", details), or None. About 10 ms for 12 MB."""
    if not db.exists() or not db.stat().st_size:
        return "missing", "no file" if not db.exists() else "an empty file"
    conn = sqlite3.connect(str(db))
    try:
        _check(conn)
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'watch_progress'").fetchone():
            return "missing", "a file without tables"
    except sqlite3.DatabaseError as e:
        if not _means_damage(e):
            raise
        return "damaged", str(e)
    finally:
        conn.close()
    return None


def _is_good(copy: Path) -> bool:
    try:
        conn = sqlite3.connect(f"{copy.resolve().as_uri()}?mode=ro", uri=True)
        try:
            _check(conn)
            conn.execute("SELECT COUNT(*) FROM watch_progress").fetchone()
            return True
        finally:
            conn.close()
    except sqlite3.Error as e:
        log.warning("the copy %s can't be used: %s", copy.name, e)
        return False


def _put_back(db: Path, source: Path | None) -> Path | None:
    """Move the database's files aside, all of them (a -wal left behind would
    damage the next database), and put *source* in place. Returns where they
    went."""
    new = db.with_name(db.name + ".new")
    if source:
        shutil.copyfile(source, new)  # first: a full disk stops it here
    old = [p for p in (db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")) if p.exists()]
    aside = None
    if old:
        aside = folder(db) / f"damaged-{time.strftime('%Y-%m-%d-%H%M%S')}"
        aside.mkdir(parents=True)
        for p in old:
            os.replace(p, aside / p.name)
    if source:
        os.replace(new, db)
    return aside


def repair(db_path) -> dict | None:
    """Replace a missing or damaged database. In this order:
    1. itself, when only the TMDB cache is damaged: nothing is lost;
    2. the newest good copy;
    3. an empty one (init_db makes it). Better than an app that doesn't start:
       the history comes back from Drive, and the damaged files are kept.

    Returns None when nothing was wrong or nothing was lost, or
    {"reason": "missing" | "damaged", "copy": "2026-12-24" | None} for the page."""
    db = Path(db_path)
    problem = _problem(db)
    if problem is None:
        return None
    reason, details = problem
    if reason == "missing" and not copies(db):
        return None  # a new install
    if reason == "damaged":
        log.error("the database is damaged: %s", details)
        itself = folder(db) / "rebuilt.db"
        itself.parent.mkdir(exist_ok=True)
        try:
            rows = _write_copy(db, itself)
        except sqlite3.DatabaseError as e:
            if not _means_damage(e) and not isinstance(e, sqlite3.IntegrityError):
                raise
            log.error("it can't be read completely: %s", e)
        else:
            aside = _put_back(db, itself)
            itself.unlink()
            log.warning("only the TMDB cache or an index was damaged: rebuilt the database, "
                        "%d watch rows, nothing lost. The damaged files are in %s", rows, aside)
            return None
    source = next(filter(_is_good, copies(db)), None)
    aside = _put_back(db, source)
    log.error("the database was %s (%s): %s. The old files are in %s", reason, details,
              f"put back the copy {source.name}" if source else "no good copy, starting with an empty one",
              aside or "(there were none)")
    return {"reason": reason, "copy": source.stem.removeprefix("home_media-") if source else None}
