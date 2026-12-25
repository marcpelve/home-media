"""Local library endpoints.

Mounted at /watch in main.py. Serves the Continue Watching row for the home
screen: local watch_progress rows (source of truth) enriched with TMDB
metadata (cached, so it stays fast and works offline after first load).
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from app import library, seasons, watch
from app.sync import normalize_ts, push_key_for
from app.title_identity import TYPES, resolve_type_db
from app.tmdb import SavedAnswers, saved_answers_first

log = logging.getLogger("app.library")

router = APIRouter(prefix="/watch", tags=["library"])


def next_aired_episode(details: dict, season: int, episode: int):
    """The episode after (season, episode) that has already aired, or None.

    Uses a TMDB tv details payload: `seasons` (episode_count per season;
    specials, season 0, skipped; a season's numbers don't always start at 1,
    seasons.season_starts) and `last_episode_to_air`. episode_count
    includes announced episodes, so the aired check is what stops a card for
    an episode that isn't out yet. Without last_episode_to_air nothing counts
    as aired.
    """
    last = details.get("last_episode_to_air") or {}
    last_s, last_e = last.get("season_number"), last.get("episode_number")
    if not isinstance(last_s, int) or not isinstance(last_e, int):
        return None
    starts = seasons.season_starts(details)
    candidate = None
    for n, count in seasons.regular_seasons(details):
        if n < season or not count:
            continue
        if n == season:
            nxt = seasons.real_number(starts, season, episode) + 1
            if nxt < starts[n] + count:
                candidate = (n, nxt)
                break
            continue
        candidate = (n, starts[n])
        break
    if candidate is None or candidate > (last_s, last_e):
        return None
    return candidate


@router.get("")
async def watch_list(request: Request):
    """Continue Watching: one card per show/movie, most recently watched first.

    "Watched" is when you finished an episode (completed_at) or, for one in
    progress, its last update. Not updated_at alone: a Trakt import stamps
    every row it writes with the import time (sync needs that), which would
    put years-old shows at the front.

    A TV show stays while there is something left to watch, as one card:
    - the furthest completed episode (highest season, then episode; specials
      ignored) is where the user is up to;
    - resume target is the first not-yet-completed episode with a progress
      row after that point, else the next episode that has aired (from the
      show's TMDB seasons and last_episode_to_air), shown with no progress;
    - with no completed episodes, the first not-yet-completed started one.
    A show drops out when the user is caught up on aired episodes. Partly
    watched episodes before the furthest completed one (an old abandoned
    play, a rewatch) don't hold it in the row. A movie is a single card while
    it is incomplete. Titles that cannot be resolved (offline, unknown id) are
    skipped so the row still renders the rest.

    The TMDB part can be a day old (saved_answers_first), so an episode from
    last night may still be missing. `refreshing` is then how many new answers
    are being fetched, and GET /watch/refreshed says when they're here.
    """
    with saved_answers_first() as saved:
        items = await continue_watching(request.app.state.db_path,
                                        request.app.state.tmdb_client)
    request.app.state.continue_saved = saved
    if saved.refreshes:
        log.info("home: Continue Watching used %d saved answers, fetching the new ones",
                 len(saved.refreshes))
    return {"items": items, "refreshing": len(saved.refreshes)}


@router.get("/refreshed")
async def watch_refreshed(request: Request):
    """Whether the new answers behind the last GET /watch are here, and how
    many differ. Asked again and again rather than held open: a request that
    waits would delay closing the app."""
    saved = getattr(request.app.state, "continue_saved", None) or SavedAnswers()
    return {"done": saved.done, "changed": saved.changed}


# How many titles Continue Watching looks up at once. Overlapping the
# network waits is the gain; 4 keeps a low-end HTPC from opening a burst of
# connections and stays far under TMDB's rate limit (~50 requests/s).
CW_CONCURRENCY = 4


async def continue_watching(db_path: str, client, concurrency: int = CW_CONCURRENCY,
                            need_imdb: bool = False) -> list[dict]:
    """The Continue Watching items (see watch_list), sorted.

    Pass 1 picks each title's resume point from the DB alone; pass 2 looks
    the titles up on TMDB, up to `concurrency` at a time; pass 3 builds the
    cards in pass-1 order, then sorts by last watched. The measuring script
    (scripts/measure_home.py) runs it with concurrency=1, need_imdb=True to
    time the old sequential behaviour.
    """
    started = time.monotonic()
    fetches_before = getattr(client, "network_fetches", 0)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT title_id, type, season, episode, position_ms, duration_ms, "
            "completed, completed_at, updated_at FROM watch_progress "
            "ORDER BY updated_at DESC"
        ).fetchall()
        hidden = {
            (r[0], r[1]): normalize_ts(r[2])
            for r in conn.execute(
                "SELECT title_id, type, hidden_at FROM continue_hidden"
            ).fetchall()
        }
    finally:
        conn.close()

    # Group rows by title; display order is sorted by last watched below.
    # Keyed by (tmdb_id, type): movie and tv ids collide (tv 79744 is The
    # Rookie, movie 79744 Susanna tutta panna).
    by_title = {}
    for r in rows:
        by_title.setdefault((r["title_id"], r["type"]), []).append(r)

    # Pass 1: the DB decides which titles may have a card and where.
    candidates = []  # (title_id, media_type, resume_row, next_up)
    last_watched = {}
    for (title_id, media_type), trows in by_title.items():
        # A row that is neither watched nor started (position 0) is not
        # progress: it is what "Unmark watched" leaves behind (the row is kept
        # so sync carries the change), and it must not pull a show back into
        # the row.
        trows = [r for r in trows if r["completed"] or (r["position_ms"] or 0) > 0]
        if not trows:
            continue
        ep_rows = [
            r for r in trows
            if r["season"] is not None and r["episode"] is not None
        ]
        movie_row = next(
            (r for r in trows if r["season"] is None and r["episode"] is None),
            None,
        )

        next_up = None  # (season, episode) to resume at with no progress yet
        if ep_rows:
            done = [(r["season"], r["episode"]) for r in ep_rows
                    if r["completed"] and r["season"] > 0]
            upto = max(done) if done else None
            incomplete = [r for r in ep_rows if not r["completed"]
                          and (upto is None or (r["season"], r["episode"]) > upto)]
            if incomplete:
                resume = min(incomplete, key=lambda r: (r["season"], r["episode"]))
            elif upto is not None:
                next_up = upto  # resolved against TMDB below
                resume = next(r for r in ep_rows
                              if (r["season"], r["episode"]) == upto)
            else:
                continue
        elif movie_row is not None:
            if movie_row["completed"]:
                continue
            resume = movie_row
        else:
            continue

        if media_type not in TYPES:
            media_type = "tv" if ep_rows else "movie"
        last_watched[(title_id, media_type)] = max(_watched_at(r) for r in trows)
        hidden_at = hidden.get((title_id, media_type))
        if hidden_at is not None and last_watched[(title_id, media_type)] < hidden_at:
            continue  # removed by hand, nothing watched since
        candidates.append((title_id, media_type, resume, next_up))

    # Pass 2: TMDB details, a few at a time. A title that can't be resolved
    # (offline, unknown id) is skipped so the row still renders the rest.
    gate = asyncio.Semaphore(max(1, concurrency))

    async def lookup(title_id, media_type):
        async with gate:
            try:
                # Typed lookup: the untyped one tries movie first and turned
                # The Rookie's card into a 1957 movie.
                return await client.title_typed(title_id, media_type, need_imdb=need_imdb)
            except Exception:
                return None

    details_list = await asyncio.gather(*(lookup(t, m) for t, m, _, _ in candidates))

    # Anime with a season layout (v0.4.0): the cards' labels use its numbers.
    # Only anime look anything up (cached episode groups).
    async def layout_for(title_id, media_type, details):
        if details is None or media_type != "tv" or not seasons.is_anime(details):
            return None
        async with gate:
            return (await seasons.season_layout(client, db_path, details))["layout"]

    layouts = await asyncio.gather(*(layout_for(t, m, det) for (t, m, _, _), det
                                     in zip(candidates, details_list)))

    # Pass 3: the cards, in pass-1 order, then sorted.
    items = []
    for (title_id, media_type, resume, next_up), details in zip(candidates, details_list):
        if details is None:
            continue
        if next_up is not None:
            next_up = next_aired_episode(details, *next_up)
            if next_up is None:
                continue  # caught up on everything that has aired
            items.append({
                "title_id": title_id,
                "title": details.get("title") or details.get("name"),
                "type": media_type,
                "anime": seasons.is_anime(details),  # the Anime tab (v0.4.2)
                "poster": f"/tmdb/poster/{title_id}?size=w342&type={media_type}",
                "season": next_up[0],
                "episode": next_up[1],
                "position_ms": 0,
                "duration_ms": None,
                "completed": False,
                "updated_at": resume["updated_at"],
            })
            continue
        items.append({
            "title_id": title_id,
            "title": details.get("title") or details.get("name"),
            "type": media_type,
            "anime": seasons.is_anime(details),
            "poster": f"/tmdb/poster/{title_id}?size=w342&type={media_type}",
            "season": resume["season"],
            "episode": resume["episode"],
            "position_ms": resume["position_ms"],
            "duration_ms": resume["duration_ms"],
            "completed": bool(resume["completed"]),
            "updated_at": resume["updated_at"],
        })
    for it, layout in _with_layouts(items, candidates, details_list, layouts):
        shown = seasons.to_display(layout, it["season"], it["episode"])
        if shown:
            it["display_season"], it["display_episode"] = shown
    items.sort(key=lambda it: last_watched[(it["title_id"], it["type"])],
               reverse=True)
    log.info("continue watching: %d titles, %d TMDB fetches, %d ms",
             len(candidates), getattr(client, "network_fetches", 0) - fetches_before,
             (time.monotonic() - started) * 1000)
    return items


def _with_layouts(items, candidates, details_list, layouts):
    """(item, its title's layout) for the items that have one."""
    by_title = {(t, m): lay for (t, m, _, _), det, lay in zip(candidates, details_list, layouts)
                if lay}
    return [(it, by_title[(it["title_id"], it["type"])]) for it in items
            if (it["title_id"], it["type"]) in by_title]


def _watched_at(row) -> str:
    if row["completed"] and row["completed_at"]:
        return normalize_ts(row["completed_at"])
    return normalize_ts(row["updated_at"])


@router.get("/progress/{tmdb_id}")
async def watch_progress(request: Request, tmdb_id: int,
                        season: int | None = None, episode: int | None = None,
                        media_type: str | None = Query(None, alias="type")):
    """Progress for a title (and a specific episode when given).

    With season+episode, returns that exact row. Without them, returns the
    current episode: the most recently updated row that has an episode number
    (TV). Returns an empty object when there is none, so the caller falls back
    to its own default (e.g. S01E01).
    """
    db = request.app.state.db_path
    media_type = resolve_type_db(db, tmdb_id, media_type, season, episode)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        if season is not None and episode is not None:
            row = conn.execute(
                "SELECT season, episode, position_ms, duration_ms, completed "
                "FROM watch_progress WHERE title_id = ? AND type = ? "
                "AND season IS ? AND episode IS ?",
                (tmdb_id, media_type, season, episode),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT season, episode, position_ms, duration_ms, completed "
                "FROM watch_progress WHERE title_id = ? AND type = ? "
                "AND episode IS NOT NULL ORDER BY updated_at DESC LIMIT 1",
                (tmdb_id, media_type),
            ).fetchone()
            if row is None:
                # No episode rows (a movie): fall back to the title-level row so
                # resume can read a movie's saved position.
                row = conn.execute(
                    "SELECT season, episode, position_ms, duration_ms, completed "
                    "FROM watch_progress WHERE title_id = ? AND type = ? "
                    "AND episode IS NULL ORDER BY updated_at DESC LIMIT 1",
                    (tmdb_id, media_type),
                ).fetchone()
    finally:
        conn.close()
    if row is None:
        return {}
    return {
        "season": row["season"],
        "episode": row["episode"],
        "position_ms": row["position_ms"],
        "duration_ms": row["duration_ms"],
        "completed": bool(row["completed"]),
    }


@router.get("/progress/{tmdb_id}/season/{season}")
async def watch_season_progress(request: Request, tmdb_id: int, season: int):
    """All episodes' progress for a season: {episode: {completed, position_ms, duration_ms}}."""
    conn = sqlite3.connect(request.app.state.db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT episode, position_ms, duration_ms, completed "
            "FROM watch_progress WHERE title_id = ? AND type = 'tv' "
            "AND season = ? AND episode IS NOT NULL",
            (tmdb_id, season),
        ).fetchall()
    finally:
        conn.close()
    result = {}
    for r in rows:
        result[r["episode"]] = {
            "completed": bool(r["completed"]),
            "position_ms": r["position_ms"],
            "duration_ms": r["duration_ms"],
        }
    return result


class MarkRequest(BaseModel):
    """What to mark (or unmark) watched.

    A movie: title_id (+ type). One episode: season + episode. Several
    episodes of a season ("up to here", a season's aired episodes): season +
    episodes. whole_season: season + episode_count marks that many from the
    season's first (seasons.season_starts, from the cached TMDB details);
    unmarking a whole season or show clears every row it has.
    """
    title_id: int
    type: str | None = None
    season: int | None = None
    episode: int | None = None
    episodes: list[int] | None = None
    whole_season: bool = False
    whole_show: bool = False
    episode_count: int | None = None


def _season_start(db: str, title_id: int, season: int) -> int:
    """The number of a season's first episode, from the TMDB details cached
    when the show was opened; 1 without them."""
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        details = library._cached_details(conn, title_id, "tv")
    finally:
        conn.close()
    return seasons.season_starts(details or {}).get(season, 1)


def _schedule_push(request: Request, db: str, title_id: int, media_type: str) -> None:
    # Debounced cloud push: one title doc per mark, however many episodes.
    pusher = getattr(request.app.state, "pusher", None)
    if pusher is not None:
        key = push_key_for(db, title_id, media_type)
        if key:
            pusher.schedule(key)


@router.post("/complete")
def complete(req: MarkRequest, request: Request):
    """Mark a movie, one episode, a list of a season's episodes, or a whole
    season as watched.

    Position is preserved (a half-watched item stays half-watched, just
    flagged complete) so the row still feeds the Trakt push on next sync.
    """
    db = request.app.state.db_path
    media_type = resolve_type_db(db, req.title_id, req.type, req.season, req.episode)
    if req.season is not None and req.episodes:
        eps = sorted({e for e in req.episodes if e >= 1})
        for ep in eps:
            watch.upsert_complete(db, req.title_id, req.season, ep, media_type)
        count = len(eps)
    elif req.whole_season and req.season is not None:
        count = req.episode_count or 0
        first = _season_start(db, req.title_id, req.season)
        for ep in range(first, first + count):
            watch.upsert_complete(db, req.title_id, req.season, ep, media_type)
    elif req.season is not None and req.episode is not None:
        watch.upsert_complete(db, req.title_id, req.season, req.episode, media_type)
        count = 1
    else:
        watch.upsert_complete(db, req.title_id, None, None, media_type)
        count = 1
    _schedule_push(request, db, req.title_id, media_type)
    return {"completed": count}


@router.post("/uncomplete")
def uncomplete(req: MarkRequest, request: Request):
    """Mark a movie, one episode, a list of episodes, a whole season or a
    whole show as NOT watched (completed and position cleared).

    Only existing rows change: an episode with no row is already unwatched.
    """
    db = request.app.state.db_path
    media_type = resolve_type_db(db, req.title_id, req.type, req.season, req.episode)
    targets: list[tuple[int | None, int | None]]
    if req.whole_show or (req.whole_season and req.season is not None):
        conn = sqlite3.connect(db)
        try:
            sql = ("SELECT season, episode FROM watch_progress WHERE title_id = ? "
                   "AND type = ? AND episode IS NOT NULL")
            args: list = [req.title_id, media_type]
            if not req.whole_show:
                sql += " AND season = ?"
                args.append(req.season)
            targets = [(r[0], r[1]) for r in conn.execute(sql, args).fetchall()]
        finally:
            conn.close()
    elif req.season is not None and req.episodes:
        targets = [(req.season, e) for e in sorted(set(req.episodes))]
    elif req.season is not None and req.episode is not None:
        targets = [(req.season, req.episode)]
    else:
        targets = [(None, None)]
    count = sum(
        1 for s, e in targets
        if watch.upsert_uncomplete(db, req.title_id, s, e, media_type)
    )
    if count:
        _schedule_push(request, db, req.title_id, media_type)
    return {"uncompleted": count}


class HideRequest(BaseModel):
    title_id: int
    type: str


@router.post("/hide")
def hide(req: HideRequest, request: Request):
    """Remove a title from Continue Watching until it is watched again.

    It only hides the card and changes no watch progress. Synced (v0.3.0
    item 22): the title's doc carries hidden_at, so a push is scheduled like
    any other change here, which also puts it among the keys leave_sync
    pushes when the app closes."""
    if req.type not in TYPES:
        raise HTTPException(status_code=400, detail="type must be movie or tv")
    conn = sqlite3.connect(request.app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO continue_hidden (title_id, type, hidden_at) "
            "VALUES (?, ?, datetime('now')) ON CONFLICT(title_id, type) "
            f"DO UPDATE SET hidden_at = {watch.newer_than('continue_hidden.hidden_at')}",
            (req.title_id, req.type),
        )
        conn.commit()
    finally:
        conn.close()
    _schedule_push(request, request.app.state.db_path, req.title_id, req.type)
    return {"hidden": True}


@router.get("/progress/{tmdb_id}/watched")
def watched_episodes(request: Request, tmdb_id: int):
    """A show's completed episodes by season: {season: [episode, ...]}.

    Lets the detail page label the season/show buttons (Mark vs Unmark)
    without loading every season's progress."""
    conn = sqlite3.connect(request.app.state.db_path)
    try:
        rows = conn.execute(
            "SELECT season, episode FROM watch_progress WHERE title_id = ? "
            "AND type = 'tv' AND completed = 1 AND season IS NOT NULL "
            "AND episode IS NOT NULL ORDER BY season, episode",
            (tmdb_id,),
        ).fetchall()
    finally:
        conn.close()
    out: dict[int, list[int]] = {}
    for season, episode in rows:
        out.setdefault(season, []).append(episode)
    return out


def aired_episode_count(details: dict) -> int | None:
    """How many regular episodes (specials, season 0, left out) have aired,
    from a TMDB tv details payload: every episode of the seasons before
    last_episode_to_air's, plus that season's up to it. episode_count also
    counts announced episodes, so it can't be summed alone. None when TMDB
    has no last_episode_to_air."""
    last = details.get("last_episode_to_air") or {}
    last_s, last_e = last.get("season_number"), last.get("episode_number")
    if not isinstance(last_s, int) or not isinstance(last_e, int) or last_s < 1:
        return None
    return len(seasons.aired_episodes(details))


class StatusTitle(BaseModel):
    id: int
    type: str


class StatusRequest(BaseModel):
    titles: list[StatusTitle]


# Cards ask for one row or grid at a time; a cap keeps a bad caller from
# turning one request into hundreds of TMDB lookups.
STATUS_MAX_TITLES = 200


@router.post("/status")
async def watch_status(req: StatusRequest, request: Request):
    """Watch status for a set of cards: {"status": {"<type>:<id>": s or None}}.

    A movie: frac (position / duration, 1 when completed) and done.
    A show: watched (completed regular episodes that have aired), aired, done
    when every aired episode is watched, and frac = (watched + the furthest
    in-progress episode's part) / aired. A new episode airing turns a done
    show back into a nearly full bar.
    None: nothing watched or started, or a show TMDB can't count. Only titles
    with watch rows are looked up on TMDB (cached), a few at a time.
    """
    if len(req.titles) > STATUS_MAX_TITLES:
        raise HTTPException(status_code=400, detail=f"at most {STATUS_MAX_TITLES} titles")
    wanted = {(t.id, t.type) for t in req.titles if t.type in TYPES}
    out: dict[str, dict | None] = {f"{t}:{i}": None for i, t in wanted}
    if not wanted:
        return {"status": out}
    ids = sorted({i for i, _ in wanted})
    conn = sqlite3.connect(request.app.state.db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT title_id, type, season, episode, position_ms, duration_ms, "
            "completed, updated_at FROM watch_progress WHERE title_id IN (%s)"
            % ",".join("?" * len(ids)), ids,
        ).fetchall()
    finally:
        conn.close()

    by_title: dict[tuple[int, str], list] = {}
    for r in rows:
        key = (r["title_id"], r["type"])
        # Unmarking leaves a row with no progress (kept for sync): not watched.
        if key in wanted and (r["completed"] or (r["position_ms"] or 0) > 0):
            by_title.setdefault(key, []).append(r)

    shows = []
    for (tmdb_id, media_type), trows in by_title.items():
        if media_type == "movie":
            m = next((r for r in trows if r["season"] is None and r["episode"] is None), None)
            if m is None:
                continue
            if m["completed"]:
                out[f"movie:{tmdb_id}"] = {"frac": 1.0, "done": True}
            elif (m["duration_ms"] or 0) > 0:
                out[f"movie:{tmdb_id}"] = {
                    "frac": min(1.0, m["position_ms"] / m["duration_ms"]), "done": False}
        else:
            shows.append((tmdb_id, trows))

    gate = asyncio.Semaphore(CW_CONCURRENCY)
    client = request.app.state.tmdb_client

    async def details_for(tmdb_id):
        async with gate:
            try:
                return await client.title_typed(tmdb_id, "tv")
            except Exception:
                return None

    details_list = await asyncio.gather(*(details_for(t) for t, _ in shows))
    for (tmdb_id, trows), details in zip(shows, details_list):
        aired = aired_episode_count(details) if details else None
        if not aired:
            continue
        last = details["last_episode_to_air"]
        last_ep = (last["season_number"], last["episode_number"])
        eps = [r for r in trows if r["season"] is not None and r["episode"] is not None
               and r["season"] > 0 and (r["season"], r["episode"]) <= last_ep]
        # real_number: a row from before v0.5.0 and the real one for the same
        # episode count once.
        starts = seasons.season_starts(details)
        watched = len({(r["season"], seasons.real_number(starts, r["season"], r["episode"]))
                       for r in eps if r["completed"]})
        started = [r for r in eps if not r["completed"] and (r["duration_ms"] or 0) > 0]
        part = 0.0
        if started:
            cur = max(started, key=lambda r: (r["season"], r["episode"]))
            part = min(1.0, cur["position_ms"] / cur["duration_ms"])
        if watched == 0 and part == 0:
            continue
        watched = min(watched, aired)
        out[f"tv:{tmdb_id}"] = {
            "frac": min(1.0, (watched + part) / aired),
            "done": watched >= aired,
            "watched": watched,
            "aired": aired,
        }
    return {"status": out}
