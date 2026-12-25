"""SQLite schema and connection helper.

The local DB is the source of truth for all watch progress and library state.
It works fully offline; Trakt sync is a best-effort overlay.
"""

import os
import re
import sqlite3
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS titles (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id       INTEGER NOT NULL,
    imdb_id       TEXT,
    type          TEXT NOT NULL CHECK(type IN ('movie','tv')),
    title         TEXT NOT NULL,
    year          INTEGER,
    poster_path   TEXT,
    backdrop_path TEXT,
    overview      TEXT,
    runtime       INTEGER,
    genres        TEXT,
    first_air_date TEXT,
    status        TEXT,
    added_at      TEXT DEFAULT (datetime('now')),
    updated_at    TEXT DEFAULT (datetime('now')),
    device        TEXT
);

CREATE TABLE IF NOT EXISTS episodes (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    title_id  INTEGER NOT NULL REFERENCES titles(id),
    season    INTEGER NOT NULL,
    episode   INTEGER NOT NULL,
    title     TEXT,
    overview  TEXT,
    runtime   INTEGER,
    still_path TEXT,
    air_date  TEXT
);

CREATE TABLE IF NOT EXISTS watch_progress (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    -- title_id is the TMDB id, not titles.id; (title_id, type) names the title.
    title_id      INTEGER NOT NULL REFERENCES titles(id),
    type          TEXT CHECK(type IN ('movie','tv')),
    season        INTEGER,
    episode       INTEGER,
    position_ms   INTEGER NOT NULL DEFAULT 0,
    duration_ms   INTEGER NOT NULL DEFAULT 0,
    completed     INTEGER NOT NULL DEFAULT 0,
    completed_at  TEXT,
    updated_at    TEXT DEFAULT (datetime('now')),
    device        TEXT
);

CREATE TABLE IF NOT EXISTS sources_cache (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title_id   INTEGER NOT NULL REFERENCES titles(id),
    hash       TEXT NOT NULL,
    quality    TEXT,
    size_gb    REAL,
    seeders    INTEGER,
    provider   TEXT,
    scraped_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS debrid_state (
    hash         TEXT PRIMARY KEY,
    cached       INTEGER NOT NULL DEFAULT 0,
    torbox_added INTEGER NOT NULL DEFAULT 0,
    added_at     TEXT,
    note         TEXT,
    -- When Torbox was last asked (UTC). A "not cached" answer expires
    -- (torbox.NOT_CACHED_TTL_H); NULL counts as stale.
    checked_at   TEXT
);

CREATE TABLE IF NOT EXISTS downloads (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    -- title_id is the TMDB id, not titles.id; (title_id, type) names the title.
    title_id     INTEGER NOT NULL REFERENCES titles(id),
    type         TEXT CHECK(type IN ('movie','tv')),
    episode      INTEGER,
    hash         TEXT NOT NULL,
    file_path    TEXT,
    size_bytes   INTEGER,
    status       TEXT NOT NULL DEFAULT 'queued'
                 CHECK(status IN ('queued','downloading','done','failed')),
    progress     REAL NOT NULL DEFAULT 0,
    created_at   TEXT DEFAULT (datetime('now')),
    completed_at TEXT,
    -- season (TV): episodes of different seasons share episode numbers.
    season       INTEGER,
    -- error: why a failed download failed, shown in the Failed list.
    error        TEXT
);

CREATE TABLE IF NOT EXISTS trakt_sync (
    last_sync_at  TEXT,
    pending_count INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT
);

CREATE TABLE IF NOT EXISTS sync_status (
    last_sync_at  TEXT,
    last_push_at  TEXT,
    pending_count INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Titles removed from Continue Watching by hand. A title comes back once
-- it has watch activity newer than hidden_at. Synced via the title doc's
-- hidden_at (sync.build_title_doc / _merge_hidden).
CREATE TABLE IF NOT EXISTS continue_hidden (
    title_id   INTEGER NOT NULL,
    type       TEXT    NOT NULL,
    hidden_at  TEXT    NOT NULL,
    PRIMARY KEY (title_id, type)
);

-- How an anime's seasons are shown (v0.4.0): "auto", "tmdb" or
-- "group:<TMDB episode group id>" (app/seasons.py). Display only: progress
-- stays in TMDB numbering. Synced via the title doc's season_layout
-- (sync.build_title_doc / _merge_season_layout).
CREATE TABLE IF NOT EXISTS season_layout (
    title_id   INTEGER NOT NULL,
    type       TEXT    NOT NULL,
    choice     TEXT    NOT NULL,
    chosen_at  TEXT    NOT NULL,
    PRIMARY KEY (title_id, type)
);

-- The version (file id + modifiedTime) and data timestamp of each remote
-- doc this PC last read and merged, or wrote itself (v0.4.4), per storage location (v0.4.3). A doc
-- whose version is unchanged isn't downloaded again (sync._pull); the
-- stored row_times (v0.5.1, the time of each row in the doc) stand in for
-- it when deciding whether to push. Without them the doc is read once more.
-- A different location (a new HomeMedia folder) has no rows, so everything
-- is read once. data_ts, the newest of those times, is only for v0.4.3 to
-- v0.5.0, in case the user goes back to one.
CREATE TABLE IF NOT EXISTS remote_seen (
    scope    TEXT NOT NULL,
    key      TEXT NOT NULL,
    version  TEXT NOT NULL,
    data_ts  TEXT NOT NULL,
    row_times TEXT,
    PRIMARY KEY (scope, key)
);

CREATE TABLE IF NOT EXISTS tmdb_cache (
    path         TEXT PRIMARY KEY,
    payload      TEXT NOT NULL,
    created_at   REAL NOT NULL,
    ttl_seconds  INT  NOT NULL
);
"""


def _migrate_device_column(conn: sqlite3.Connection) -> None:
    """Add a nullable ``device`` column to titles/watch_progress if absent.

    Idempotent: on a fresh DB the column is created by the schema and this
    is a no-op. On a legacy DB the column is missing, so we ALTER it in and,
    on that transition only, backfill the pre-existing NULL rows with the
    configured ``device_id`` (falling back to ``'default'``) and stamp
    ``updated_at``. Stamping establishes a clean cutover baseline for the
    first cloud push (PLAN.md S16 P-M1); rows already carrying a device are
    left untouched, and re-running init never re-stamps them.
    """
    for table in ("titles", "watch_progress"):
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "device" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN device TEXT")
            conn.execute(
                f"""
                UPDATE {table}
                SET device = COALESCE(
                        (SELECT value FROM settings WHERE key = 'device_id'),
                        'default'
                    ),
                    updated_at = datetime('now')
                WHERE device IS NULL
                """
            )


def _migrate_default_device(conn: sqlite3.Connection) -> None:
    """One-time backfill: rows still carrying the placeholder device
    ('default' or NULL) adopt the configured device_id.

    WHY: _migrate_device_column falls back to 'default' when device_id is
    unset, so a DB created before the user set a real id keeps the
    placeholder. Once a real id exists, only the placeholder rows should
    follow it — rows with a genuine device are never touched. Idempotent:
    after the first run no row matches COALESCE(device,'default')='default'
    anymore.
    """
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'device_id'"
    ).fetchone()
    device = row[0] if row else None
    if device in (None, "local", "default"):
        return
    for table in ("titles", "watch_progress"):
        conn.execute(
            f"UPDATE {table} SET device = ? "
            "WHERE COALESCE(device, 'default') = 'default'",
            (device,),
        )


def _migrate_type_identity(conn: sqlite3.Connection) -> None:
    """Make (tmdb_id, type) the identity of a title. Idempotent.

    TMDB numbers movies and TV shows separately, so one id can be two titles
    (tv 79744 The Rookie, movie 79744 Susanna tutta panna). titles,
    watch_progress and downloads used to be keyed by tmdb_id alone, so a
    movie lookup could overwrite a show. Steps:

    1. On the migrating start only: a title stored as 'movie' that has
       episode progress was flipped by that bug, so set it back to 'tv' (its
       name is rewritten by the next typed TMDB lookup).
    2. Add a type column to watch_progress and downloads and fill rows that
       lack one: episode rows are tv; otherwise the title's type; else movie.
       Re-run on every start, it also types rows a pre-migration build wrote.
    3. One titles row per (tmdb_id, type), enforced by a unique index.
    """
    wp_cols = {row[1] for row in conn.execute("PRAGMA table_info(watch_progress)")}
    if "type" not in wp_cols:
        # Only on the migrating start: afterwards a movie and a show with the
        # same id are separate rows, and episode progress for the show says
        # nothing about the movie.
        conn.execute(
            "UPDATE titles SET type = 'tv' WHERE type = 'movie' AND tmdb_id IN "
            "(SELECT title_id FROM watch_progress "
            " WHERE season IS NOT NULL OR episode IS NOT NULL)"
        )
    for table in ("watch_progress", "downloads"):
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "type" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN type TEXT")
    title_type = (
        "(SELECT t.type FROM titles t WHERE t.tmdb_id = {tbl}.title_id "
        "ORDER BY t.id LIMIT 1)"
    )
    conn.execute(
        "UPDATE watch_progress SET type = CASE "
        "WHEN season IS NOT NULL OR episode IS NOT NULL THEN 'tv' "
        f"ELSE COALESCE({title_type.format(tbl='watch_progress')}, 'movie') END "
        "WHERE type IS NULL"
    )
    conn.execute(
        "UPDATE downloads SET type = CASE "
        "WHEN episode IS NOT NULL THEN 'tv' "
        f"ELSE COALESCE({title_type.format(tbl='downloads')}, 'movie') END "
        "WHERE type IS NULL"
    )
    conn.execute(
        "DELETE FROM titles WHERE id NOT IN "
        "(SELECT MIN(id) FROM titles GROUP BY tmdb_id, type)"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_titles_tmdb_type "
        "ON titles(tmdb_id, type)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_watch_progress_title "
        "ON watch_progress(title_id, type)"
    )


def _backup_once(conn: sqlite3.Connection, backup_path: Path) -> None:
    """Copy the DB to *backup_path*, unless an earlier start did.

    Written under a temporary name first: a copy that failed (disk full)
    used to leave an empty .bak, and the next start took that for the backup
    and migrated without one. An empty file from then doesn't count either.
    Uses SQLite's backup API, which is consistent even with a WAL file."""
    if backup_path.exists() and backup_path.stat().st_size:
        return
    tmp = backup_path.with_name(backup_path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    try:
        dest = sqlite3.connect(str(tmp))
        try:
            conn.backup(dest)
        finally:
            dest.close()
        os.replace(tmp, backup_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _backup_before_type_migration(conn: sqlite3.Connection, path: Path) -> None:
    """Copy an existing DB aside once, before the (tmdb_id, type) migration.

    That migration rewrites rows (and drops duplicate title rows), so keep
    the pre-migration state next to the DB as <name>.pre-type-identity.bak.
    """
    has_wp = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='watch_progress'"
    ).fetchone()
    if not has_wp:
        return  # fresh DB: nothing to migrate
    cols = {row[1] for row in conn.execute("PRAGMA table_info(watch_progress)")}
    if "type" in cols:
        return  # already migrated
    _backup_once(conn, path.with_name(path.name + ".pre-type-identity.bak"))


_SEASON_EP = re.compile(r"S(\d{1,3})E\d{1,4}", re.IGNORECASE)


def _backup_before_download_season(conn: sqlite3.Connection, path: Path) -> None:
    """Copy an existing DB aside once, before downloads gets its season column.

    _migrate_download_columns backfills season on existing TV download rows
    (it rewrites rows), so keep the pre-migration state next to the DB as
    <name>.pre-download-season.bak. Only when there are rows to rewrite.
    """
    has_dl = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='downloads'"
    ).fetchone()
    if not has_dl:
        return  # fresh DB
    cols = {row[1] for row in conn.execute("PRAGMA table_info(downloads)")}
    if "season" in cols:
        return  # already migrated
    if not conn.execute("SELECT 1 FROM downloads LIMIT 1").fetchone():
        return  # nothing to rewrite
    _backup_once(conn, path.with_name(path.name + ".pre-download-season.bak"))


def _migrate_download_columns(conn: sqlite3.Connection) -> None:
    """Add downloads.season and downloads.error if absent. Idempotent.

    Downloads used to be keyed by episode number only, so S01E01 and S02E01
    collided (dedupe, playback, delete). On the transition only, TV rows get
    their season parsed from the file name (S02E05); rows it can't parse
    stay NULL and are handled as "season unknown" (playable, removable).
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(downloads)")}
    if "error" not in cols:
        conn.execute("ALTER TABLE downloads ADD COLUMN error TEXT")
    # v0.4.0: an anime episode's season/episode as the app shows them (its
    # season layout), for its file name and labels. NULL: same as TMDB's.
    # Dedupe, playback and delete keep using season/episode (TMDB's).
    for col in ("display_season", "display_episode"):
        if col not in cols:
            conn.execute(f"ALTER TABLE downloads ADD COLUMN {col} INTEGER")
    if "season" in cols:
        return
    conn.execute("ALTER TABLE downloads ADD COLUMN season INTEGER")
    rows = conn.execute(
        "SELECT id, file_path FROM downloads "
        "WHERE type = 'tv' AND season IS NULL AND file_path IS NOT NULL"
    ).fetchall()
    for dl_id, file_path in rows:
        m = _SEASON_EP.search(Path(file_path).name)
        if m:
            conn.execute(
                "UPDATE downloads SET season = ? WHERE id = ?",
                (int(m.group(1)), dl_id),
            )


def _migrate_debrid_checked_at(conn: sqlite3.Connection) -> None:
    """Add debrid_state.checked_at if absent. Idempotent; rows are not
    rewritten (a NULL checked_at reads as stale, so legacy "not cached"
    rows get re-checked once)."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(debrid_state)")}
    if "checked_at" not in cols:
        conn.execute("ALTER TABLE debrid_state ADD COLUMN checked_at TEXT")


def _migrate_seen_row_times(conn: sqlite3.Connection) -> None:
    """Add remote_seen.row_times if absent. Idempotent. The existing rows
    have none, so the first full sync reads every doc once and compares all
    of it (sync._load_seen): that sends what earlier versions left out."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(remote_seen)")}
    if "row_times" not in cols:
        conn.execute("ALTER TABLE remote_seen ADD COLUMN row_times TEXT")


def init_db(db_path: str | Path) -> None:
    """Create the data directory (if needed) and all tables (if not present)."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        _backup_before_type_migration(conn, path)
        _backup_before_download_season(conn, path)
        conn.executescript(_SCHEMA)
        _migrate_device_column(conn)
        _migrate_default_device(conn)
        _migrate_type_identity(conn)
        _migrate_download_columns(conn)
        _migrate_debrid_checked_at(conn)
        _migrate_seen_row_times(conn)
        conn.commit()
    finally:
        conn.close()


def get_db(db_path: str | Path) -> sqlite3.Connection:
    """Return a sqlite3 connection with Row factory for dict-like access."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn
