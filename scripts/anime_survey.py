"""anime_survey.py - how TMDB lays out anime seasons (one-off research).

Collects, for the most popular and most voted Japanese animated shows on TMDB
(about 200 of each, merged) plus every anime in your own watch history:
  - the show's TMDB seasons (episode counts, status, last aired episode);
  - each season's episodes (season/episode numbers and air dates only);
  - the show's episode groups, with every group's seasons and episodes;
  - its TVDB id (from TMDB's external ids).
The result decides how Home Media should show anime seasons (TMDB's own
seasons, an episode group, or air-date gaps / mapping data).

It reads the TMDB key the app saved, from your database, read-only, and
never prints it. It writes nothing to the database. Output:
  %LOCALAPPDATA%\\HomeMedia\\logs\\anime_survey.json
and a short summary on screen. Takes about a minute and a half (~2,500 TMDB requests,
6 at a time, well under TMDB's rate limit).

  backend\\.venv\\Scripts\\python scripts\\anime_survey.py   (from the repo root)
  backend\\.venv\\Scripts\\python scripts\\anime_survey.py --top 200 --db D:\\other\\home_media.db
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

API = "https://api.themoviedb.org/3"
ANIMATION = 16
WORKERS = 6


def default_db() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "HomeMedia" / "home_media.db"


def read_db(db: Path) -> tuple[str, list[int]]:
    """(TMDB key, your watched tv ids). Read-only; the key is never printed."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = 'tmdb_api_key'").fetchone()
        mine = [r[0] for r in conn.execute(
            "SELECT DISTINCT title_id FROM watch_progress WHERE type = 'tv'")]
    finally:
        conn.close()
    if not row or not row[0]:
        sys.exit("No TMDB key saved in the app (Settings > Accounts). Nothing done.")
    return row[0], mine


class Tmdb:
    def __init__(self, key: str):
        self._http = httpx.Client(base_url=API, timeout=20,
                                  headers={"Authorization": f"Bearer {key}"})
        self._lock = threading.Lock()
        self.requests = 0

    def get(self, path: str, **params):
        for attempt in range(5):
            r = self._http.get(path, params=params)
            with self._lock:
                self.requests += 1
            if r.status_code == 429:
                time.sleep(float(r.headers.get("Retry-After", "2")) + attempt)
                continue
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"{path}: still rate limited")


def discover(tmdb: Tmdb, sort: str, top: int) -> list[int]:
    ids = []
    page = 1
    while len(ids) < top:
        d = tmdb.get("/discover/tv", with_genres=ANIMATION, with_original_language="ja",
                     sort_by=sort, page=page)
        results = (d or {}).get("results") or []
        if not results:
            break
        ids += [r["id"] for r in results]
        page += 1
    return ids[:top]


def is_anime(details: dict) -> bool:
    genres = {g.get("id") for g in details.get("genres") or []}
    jp = details.get("original_language") == "ja" or "JP" in (details.get("origin_country") or [])
    return ANIMATION in genres and jp


def episode_rows(eps) -> list[dict]:
    return [{"s": e.get("season_number"), "e": e.get("episode_number"),
             "air": e.get("air_date"), "order": e.get("order")} for e in eps or []]


def survey_show(tmdb: Tmdb, tv_id: int) -> dict | None:
    d = tmdb.get(f"/tv/{tv_id}", append_to_response="external_ids")
    if not d:
        return None
    show = {
        "id": tv_id,
        "name": d.get("name"),
        "original_name": d.get("original_name"),
        "anime": is_anime(d),
        "first_air_date": d.get("first_air_date"),
        "status": d.get("status"),
        "number_of_episodes": d.get("number_of_episodes"),
        "popularity": d.get("popularity"),
        "vote_count": d.get("vote_count"),
        "tvdb_id": (d.get("external_ids") or {}).get("tvdb_id"),
        "last_aired": ({"s": d["last_episode_to_air"].get("season_number"),
                        "e": d["last_episode_to_air"].get("episode_number"),
                        "air": d["last_episode_to_air"].get("air_date")}
                       if d.get("last_episode_to_air") else None),
        "seasons": [],
        "episode_groups": [],
    }
    if not show["anime"]:
        return show
    for s in d.get("seasons") or []:
        n = s.get("season_number")
        sd = tmdb.get(f"/tv/{tv_id}/season/{n}") or {}
        show["seasons"].append({"n": n, "name": s.get("name"),
                                "episode_count": s.get("episode_count"),
                                "air_date": s.get("air_date"),
                                "episodes": episode_rows(sd.get("episodes"))})
    groups = (tmdb.get(f"/tv/{tv_id}/episode_groups") or {}).get("results") or []
    for g in groups:
        gd = tmdb.get(f"/tv/episode_group/{g['id']}") or {}
        show["episode_groups"].append({
            "id": g.get("id"), "name": g.get("name"), "type": g.get("type"),
            "description": (g.get("description") or "")[:200],
            "group_count": g.get("group_count"), "episode_count": g.get("episode_count"),
            "groups": [{"name": sub.get("name"), "order": sub.get("order"),
                        "episodes": episode_rows(sub.get("episodes"))}
                       for sub in gd.get("groups") or []],
        })
    return show


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", type=Path, default=default_db())
    ap.add_argument("--top", type=int, default=200, help="shows per list (default 200)")
    ap.add_argument("--out", type=Path,
                    default=Path(os.environ.get("LOCALAPPDATA", ".")) / "HomeMedia" / "logs"
                    / "anime_survey.json")
    args = ap.parse_args()

    key, mine = read_db(args.db)
    tmdb = Tmdb(key)
    started = time.monotonic()
    print(f"Listing the top {args.top} anime by popularity and by votes ...")
    lists = {
        "popular": discover(tmdb, "popularity.desc", args.top),
        "most_voted": discover(tmdb, "vote_count.desc", args.top),
    }
    tags: dict[int, set] = {}
    for name, ids in lists.items():
        for i in ids:
            tags.setdefault(i, set()).add(name)
    for i in mine:
        tags.setdefault(i, set()).add("mine")
    print(f"{len(tags)} shows to look at ({len(mine)} tv titles from your history, "
          f"non-anime ones are dropped) ...")

    shows, failed = [], []
    done = 0

    def one(tv_id):
        nonlocal done
        try:
            s = survey_show(tmdb, tv_id)
        except Exception as e:
            failed.append((tv_id, str(e)[:120]))
            s = None
        done += 1
        if done % 25 == 0:
            print(f"  {done}/{len(tags)}  ({tmdb.requests} requests)")
        return s

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for s in pool.map(one, sorted(tags)):
            if s and s["anime"]:
                s["lists"] = sorted(tags[s["id"]])
                shows.append(s)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                                    "top": args.top, "shows": shows, "failed": failed},
                                   ensure_ascii=False), encoding="utf-8")

    one_season = [s for s in shows if len([x for x in s["seasons"] if x["n"]]) == 1]
    long_one = [s for s in one_season if (s["number_of_episodes"] or 0) > 26]
    with_groups = [s for s in shows if s["episode_groups"]]
    mine_shows = [s for s in shows if "mine" in s["lists"]]
    print()
    print(f"Done in {time.monotonic() - started:.0f} s, {tmdb.requests} TMDB requests.")
    print(f"  anime shows:                   {len(shows)} (yours: {len(mine_shows)})")
    print(f"  one TMDB season:               {len(one_season)}")
    print(f"  one season over 26 episodes:   {len(long_one)}")
    print(f"  with any episode group:        {len(with_groups)}")
    if failed:
        print(f"  failed lookups:                {len(failed)}")
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
