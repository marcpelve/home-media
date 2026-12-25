"""Real seasons for anime that TMDB lumps together (v0.4.0, plan A).

TMDB keeps many modern anime as one long season (Jujutsu Kaisen: 59
episodes in "Season 1"; Blue Box's season 2 is TMDB's S1E26 onwards). The
community adds episode groups that split such a show into its real
seasons. docs/plan-v0.4.0.md has the survey behind the rule used here.

Display only: watch progress, sync, downloads and the source cache all keep
TMDB's (season, episode). A layout is the conversion table between the two.

It also knows the shows whose episode numbers run on from season to season
(season_starts, v0.5.0): everything that turns TMDB's episode counts into
episode numbers goes through it.

Used by routers/tmdb.py (the title response carries `layout`,
`layout_choices` and `layout_choice`), routers/library.py (Continue
Watching labels) and the downloads router (file names).

Layout shape (JSON):
    {"group_id": "...", "group_name": "Seasons",
     "seasons": [{"n": 1, "name": "Season 1",
                  "episodes": [{"e": 1, "s_tmdb": 1, "e_tmdb": 1,
                                "name": ..., "overview": ...,
                                "still_path": ..., "air_date": ...}]}]}
"""

from __future__ import annotations

import logging
import re
import sqlite3

from app.watch import newer_than

log = logging.getLogger("app.seasons")

ANIMATION = 16

# Group names that mean "seasons" (from the survey: "Seasons", "Production
# Seasons", "Seasonal order", and translations). Story arcs, cours,
# absolute and DVD orders are not seasons.
SEASON_NAMES = re.compile(
    r"^\s*(seasons?|production seasons|seasonal order|tv seasons|seasons \(.*\)"
    r"|temporadas|staffeln|saisons)\s*$",
    re.I,
)
PRODUCTION = 6  # TMDB episode group type
# A group may trail the newest aired episodes (they're added to its last
# season), but only by about a season: the survey's long runners (Detective
# Conan, Boruto, Hamtaro) had groups 88-191 episodes behind, which would turn
# their last season into a dumping ground.
MAX_MISSING = 26

AUTO = "auto"
TMDB_ORDER = "tmdb"


def is_anime(details: dict) -> bool:
    """Animation + Japanese origin. Everything else keeps TMDB's seasons."""
    genres = {g.get("id") for g in details.get("genres") or [] if isinstance(g, dict)}
    japanese = (details.get("original_language") == "ja"
                or "JP" in (details.get("origin_country") or []))
    return ANIMATION in genres and japanese


# How far TMDB's episode_count may trail the last aired episode before that
# means anything (season_starts).
COUNT_LAG = 2


def regular_seasons(details: dict) -> list[tuple[int, int]]:
    """(season number, episode_count) of TMDB's seasons in order, specials
    (season 0) left out."""
    return sorted((s["season_number"], s.get("episode_count") or 0)
                  for s in details.get("seasons") or []
                  if isinstance(s, dict) and isinstance(s.get("season_number"), int)
                  and s["season_number"] > 0)


def season_starts(details: dict) -> dict[int, int]:
    """{season: its first episode's number}, specials left out.

    1 for nearly every show. For a few TMDB numbers the episodes straight
    through (Naruto: S1E1-52, S2E53-104, S3E105-158, S4E159-220): 8 of the
    330 anime in the survey, where a season starts at 1 + the episodes of
    the seasons before it. The details only have counts, so the last aired
    episode tells: its number is too high for its season's own count, and
    fits where the season would be if the numbers ran on. S4E220 of 62
    episodes, after 158 others.

    Both tests allow for a count that trails by COUNT_LAG: 13 aired of "12"
    is a normal show (S2E13 after a 12-episode season would fit "running on"
    too). A number that fits neither way counts as normal, and so does a
    running show until its last season passes its own count: S1 of 12, then
    S2E13-36, reads as normal up to S2E26. desktop/src/watched.js
    (seasonStart) has the same rule: change both."""
    counts = regular_seasons(details)
    starts, before = {}, 0
    for n, count in counts:
        starts[n] = before + 1
        before += count
    last = details.get("last_episode_to_air") or {}
    last_s, last_e = last.get("season_number"), last.get("episode_number")
    count = dict(counts).get(last_s)
    if (count and isinstance(last_e, int) and starts[last_s] > 1
            and last_e > count + COUNT_LAG
            and starts[last_s] <= last_e < starts[last_s] + count + COUNT_LAG):
        return starts
    return {n: 1 for n in starts}


def real_number(starts: dict[int, int], season: int, episode: int) -> int:
    """TMDB's number for a season's episode. Only differs for a number below
    the season's first, which TMDB doesn't have: before v0.5.0 the app
    counted every season from 1, so Naruto's S3E1 was the third season's
    first episode. That is S3E105."""
    first = starts.get(season, 1)
    return episode if episode >= first else first + episode - 1


def aired_episodes(details: dict) -> list[tuple[int, int]]:
    """Regular episodes (no specials) that have aired, in TMDB order, from
    the show details: every episode of the seasons before
    last_episode_to_air's, then that season up to it."""
    last = details.get("last_episode_to_air") or {}
    last_s, last_e = last.get("season_number"), last.get("episode_number")
    if not isinstance(last_s, int) or not isinstance(last_e, int):
        return []
    starts = season_starts(details)
    out = []
    for n, count in regular_seasons(details):
        if n > last_s:
            continue
        end = last_e if n == last_s else starts[n] + count - 1
        out += [(n, e) for e in range(starts[n], end + 1)]
    return out


def _tmdb_season_count(details: dict) -> int:
    aired = aired_episodes(details)
    return len({s for s, _ in aired})


def _episode(ep: dict, n: int) -> dict:
    return {
        "e": n,
        "s_tmdb": ep.get("season_number"),
        "e_tmdb": ep.get("episode_number"),
        "name": ep.get("name"),
        "overview": ep.get("overview"),
        "still_path": ep.get("still_path"),
        "air_date": ep.get("air_date"),
    }


def build_group_layout(details: dict, group: dict) -> tuple[dict | None, list]:
    """A layout from one episode group's details, or None when the group
    can't be one: an episode twice, no aired episode in it, an aired
    episode missing before its last one (a gap, not just a group that hasn't
    caught up yet), or more than MAX_MISSING aired episodes after it. Returns (layout, missing): the aired episodes after the
    group's last, which the caller appends to its last season."""
    aired = aired_episodes(details)
    seasons, seen = [], set()
    for sub in sorted(group.get("groups") or [], key=lambda g: g.get("order") or 0):
        eps = [e for e in sorted(sub.get("episodes") or [], key=lambda e: e.get("order") or 0)
               if isinstance(e.get("season_number"), int) and e["season_number"] > 0
               and isinstance(e.get("episode_number"), int)]
        if not eps:
            continue
        for e in eps:
            key = (e["season_number"], e["episode_number"])
            if key in seen:
                return None, []
            seen.add(key)
        seasons.append({"n": len(seasons) + 1, "name": (sub.get("name") or "").strip(),
                        "episodes": [_episode(e, i + 1) for i, e in enumerate(eps)]})
    covered = [i for i, k in enumerate(aired) if k in seen]
    if not seasons or not covered:
        return None, []
    last_covered = covered[-1]
    if len(covered) != last_covered + 1:
        return None, []  # an aired episode missing in the middle
    missing = aired[last_covered + 1:]
    if len(missing) > MAX_MISSING:
        return None, []
    return {"group_id": group.get("id"), "group_name": (group.get("name") or "").strip(),
            "seasons": seasons}, missing


def auto_group(details: dict, groups: list[dict]) -> dict | None:
    """The group the app picks by itself: named like seasons, usable as a
    layout, and splitting the show into more seasons than TMDB has. Type 6
    (production) first when several qualify."""
    tmdb_seasons = _tmdb_season_count(details)
    picks = []
    for g in groups:
        if not SEASON_NAMES.match(g.get("name") or ""):
            continue
        layout, _ = build_group_layout(details, g)
        if layout and len(layout["seasons"]) > tmdb_seasons:
            picks.append(g)
    picks.sort(key=lambda g: g.get("type") != PRODUCTION)
    return picks[0] if picks else None


def choices(details: dict, groups: list[dict]) -> list[dict]:
    """What the per-show "Season layout" setting offers: TMDB order, then
    every group usable as a layout with at least two seasons."""
    out = [{"id": TMDB_ORDER, "name": "TMDB order"}]
    for g in groups:
        layout, _ = build_group_layout(details, g)
        if layout and len(layout["seasons"]) >= 2:
            out.append({"id": f"group:{g.get('id')}", "name": (g.get("name") or "").strip(),
                        "seasons": len(layout["seasons"])})
    return out


def resolve_group(details: dict, groups: list[dict], choice: str) -> dict | None:
    """The group a stored choice points at (auto: the automatic pick). A
    choice whose group is gone or no longer usable falls back to auto."""
    if choice == TMDB_ORDER:
        return None
    if choice.startswith("group:"):
        gid = choice[len("group:"):]
        for g in groups:
            if g.get("id") == gid and build_group_layout(details, g)[0]:
                return g
    return auto_group(details, groups)


def append_missing(layout: dict, missing: list[tuple[int, int]],
                   season_payloads: dict[int, dict]) -> None:
    """Put aired episodes the group doesn't hold yet at the end of its last
    season, with their details from TMDB's season payloads."""
    if not missing:
        return
    last = layout["seasons"][-1]
    for s, e in missing:
        ep = next((x for x in (season_payloads.get(s) or {}).get("episodes") or []
                   if x.get("episode_number") == e), None) or {
            "season_number": s, "episode_number": e}
        ep = dict(ep, season_number=s, episode_number=e)
        last["episodes"].append(_episode(ep, len(last["episodes"]) + 1))


def fill_details(layout: dict, season_payloads: dict[int, dict]) -> None:
    """Names, overviews, stills and air dates from TMDB's season payloads,
    for a group whose episodes came without them."""
    index = {(s, ep.get("episode_number")): ep
             for s, payload in season_payloads.items()
             for ep in (payload or {}).get("episodes") or []}
    for se in layout["seasons"]:
        for e in se["episodes"]:
            src = index.get((e["s_tmdb"], e["e_tmdb"]))
            if src:
                for k in ("name", "overview", "still_path", "air_date"):
                    if not e.get(k):
                        e[k] = src.get(k)


def to_display(layout: dict | None, season: int | None,
               episode: int | None) -> tuple[int, int] | None:
    """TMDB (season, episode) -> the layout's (season, episode), or None."""
    if not layout or season is None or episode is None:
        return None
    for s in layout["seasons"]:
        for e in s["episodes"]:
            if e["s_tmdb"] == season and e["e_tmdb"] == episode:
                return s["n"], e["e"]
    return None


def to_tmdb(layout: dict | None, season: int, episode: int) -> tuple[int, int] | None:
    """The layout's (season, episode) -> TMDB's, or None."""
    if not layout:
        return None
    for s in layout["seasons"]:
        if s["n"] == season:
            for e in s["episodes"]:
                if e["e"] == episode:
                    return e["s_tmdb"], e["e_tmdb"]
    return None


def absolute_number(details: dict, season: int, episode: int) -> int | None:
    """An episode's place in the whole show (specials left out), from TMDB's
    season episode counts: what anime releases often number by ("- 26").
    The number itself for a show numbered straight through. None when TMDB
    doesn't list that season."""
    starts = season_starts(details)
    total = 0
    for n, count in regular_seasons(details):
        if n == season:
            return total + real_number(starts, season, episode) - starts[n] + 1
        total += count
    return None


def episode_numbers(details: dict, layout: dict | None, season: int,
                    episode: int) -> dict:
    """Every way one episode may be numbered in release and file names:
    TMDB's (season, episode), the real one from the layout (same as TMDB's
    without one) and the absolute number."""
    shown = to_display(layout, season, episode) or (season, episode)
    return {"tmdb": (season, episode), "display": shown,
            "absolute": absolute_number(details, season, episode)}


# -- the stored choice (synced in the title doc, see sync.py) ---------------

def stored_choice(db_path: str, tmdb_id: int, media_type: str = "tv") -> str:
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT choice FROM season_layout WHERE title_id = ? AND type = ?",
            (tmdb_id, media_type)).fetchone()
    finally:
        conn.close()
    return row[0] if row and row[0] else AUTO


def store_choice(db_path: str, tmdb_id: int, choice: str, media_type: str = "tv") -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO season_layout (title_id, type, choice, chosen_at) "
            "VALUES (?, ?, ?, datetime('now')) ON CONFLICT(title_id, type) "
            "DO UPDATE SET choice = excluded.choice, "
            f"chosen_at = {newer_than('season_layout.chosen_at')}",
            (tmdb_id, media_type, choice))
        conn.commit()
    finally:
        conn.close()


# -- putting it together -----------------------------------------------------

async def season_layout(client, db_path: str | None, details: dict) -> dict:
    """{"layout", "layout_choices", "layout_choice"} for a tv details payload.
    Non-anime: no TMDB requests, layout None and no choices. Never raises
    (a failure just means TMDB's seasons)."""
    out = {"layout": None, "layout_choices": [], "layout_choice": AUTO}
    if not is_anime(details):
        return out
    tmdb_id = details.get("id")
    try:
        groups = await client.episode_groups_full(tmdb_id, details)
        out["layout_choices"] = choices(details, groups)
        if db_path:
            out["layout_choice"] = stored_choice(db_path, tmdb_id)
        group = resolve_group(details, groups, out["layout_choice"])
        if group is None:
            return out
        layout, missing = build_group_layout(details, group)
        if layout is None:
            return out
        # TMDB's season payloads (cached; the detail page's TMDB-order view
        # fetches the same ones): for aired episodes the group doesn't hold
        # yet, and to fill names/stills if a group's episodes lack them.
        bare = not any(e.get("name") for se in layout["seasons"] for e in se["episodes"])
        wanted = {s for s, _ in missing}
        if bare:
            wanted |= {e["s_tmdb"] for se in layout["seasons"] for e in se["episodes"]}
        payloads = {}
        for s in sorted(wanted):
            try:
                payloads[s] = await client.season_episodes(tmdb_id, s)
            except Exception:
                payloads[s] = {}
        append_missing(layout, missing, payloads)
        if bare:
            fill_details(layout, payloads)
        out["layout"] = layout
    except Exception as e:
        log.warning("seasons: no layout for tv %s: %s", tmdb_id, e)
    return out
