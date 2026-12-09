"""anime_source_probe.py - where anime sources can come from (one-off research).

For a few anime episodes that Cocoscrapers can't find (the second seasons
TMDB numbers as S1E26 and so on), asks each candidate source and records
what comes back, so v0.4.0 round 2 builds on what actually works:
  - TorBox's Search API (search-api.torbox.app) by TMDB, TheTVDB, AniList,
    MAL, Kitsu and AniDB id, with TMDB's and the real season/episode, and
    by text; with TorBox's cached check;
  - nyaa.si's RSS search, by title variants and episode number styles;
  - AnimeTosho's JSON feed, by AniDB id.

It reads the TorBox key the app saved, from your database, read-only, and
never prints or saves it. Writes nothing to the database. Output:
  %LOCALAPPDATA%\\HomeMedia\\logs\\anime_source_probe.json
and a summary table. About 60 requests; takes under a minute.

  backend\\.venv\\Scripts\\python scripts\\anime_source_probe.py   (from the repo root)
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

DB = Path(os.environ.get("LOCALAPPDATA", "")) / "HomeMedia" / "home_media.db"
OUT = Path(os.environ.get("LOCALAPPDATA", "")) / "HomeMedia" / "logs" / "anime_source_probe.json"
SEARCH_API = "https://search-api.torbox.app"

# Each case: one episode, every way of naming it. Ids from Anime-Lists and
# manami's anime-offline-database (2026-12-08).
CASES = [
    {"name": "Blue Box S2E1", "tmdb": 207347, "tmdb_se": (1, 26), "real_se": (2, 1), "abs": 26,
     "tvdb": 429934, "anilist": 189123, "mal": 61323, "kitsu": 49752, "anidb": 19249, "cour_ep": 1,
     "titles": ["Ao no Hako", "Blue Box", "Ao no Hako Season 2", "Ao no Hako 2nd Season"]},
    {"name": "Solo Leveling S2E1", "tmdb": 127532, "tmdb_se": (1, 13), "real_se": (2, 1), "abs": 13,
     "tvdb": 389597, "anilist": 176496, "mal": 58567, "kitsu": 48671, "anidb": 18576, "cour_ep": 1,
     "titles": ["Ore dake Level Up na Ken", "Solo Leveling",
                "Solo Leveling Season 2 Arise from the Shadow"]},
    {"name": "Jujutsu Kaisen S2E1", "tmdb": 95479, "tmdb_se": (1, 25), "real_se": (2, 1), "abs": 25,
     "tvdb": 377543, "anilist": 145064, "mal": 51009, "kitsu": 45857, "anidb": 17196, "cour_ep": 1,
     "titles": ["Jujutsu Kaisen", "Jujutsu Kaisen 2nd Season"]},
    {"name": "Apothecary Diaries S2E1", "tmdb": 220542, "tmdb_se": (1, 25), "real_se": (2, 1), "abs": 25,
     "tvdb": 431162, "anilist": 176301, "mal": 58514, "kitsu": 48649, "anidb": 18562, "cour_ep": 1,
     "titles": ["Kusuriya no Hitorigoto", "The Apothecary Diaries",
                "Kusuriya no Hitorigoto 2nd Season"]},
    {"name": "Spy x Family S3E2 (TMDB already right)", "tmdb": 120089, "tmdb_se": (3, 2),
     "real_se": (3, 2), "abs": 39, "tvdb": 405920, "anilist": 177937, "mal": 59027,
     "kitsu": 48939, "anidb": 18677, "cour_ep": 2,
     "titles": ["Spy x Family", "Spy x Family Season 3"]},
]


def torbox_key() -> str:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = 'torbox_api_key'").fetchone()
    finally:
        conn.close()
    if not row or not row[0]:
        sys.exit("No TorBox key saved in the app (Settings > Accounts). Nothing done.")
    return row[0]


def summarize_titles(titles, limit=8):
    return [t[:110] for t in titles[:limit]]


def torbox(http, path, params, out, label):
    t = time.monotonic()
    try:
        r = http.get(SEARCH_API + path, params={**params, "check_cache": "true", "metadata": "false"})
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        torrents = ((body.get("data") or {}).get("torrents") or []) if isinstance(body, dict) else []
        out.append({
            "source": "torbox", "query": label, "status": r.status_code,
            "message": (body.get("message") or body.get("detail") or "")[:200] if isinstance(body, dict) else "",
            "count": len(torrents),
            "cached": sum(1 for x in torrents if x.get("cached")),
            "titles": summarize_titles([x.get("raw_title") or x.get("title") or "" for x in torrents]),
            "keys": sorted(torrents[0].keys()) if torrents else [],
            "sample": {k: torrents[0].get(k) for k in ("title_parsed_data", "size", "seeders",
                                                       "tracker", "cached", "type")}
                      if torrents else None,
            "seconds": round(time.monotonic() - t, 2),
        })
    except Exception as e:
        out.append({"source": "torbox", "query": label, "error": f"{type(e).__name__}: {str(e)[:150]}"})


def nyaa(http, query, out):
    t = time.monotonic()
    try:
        r = http.get("https://nyaa.si/", params={"page": "rss", "q": query, "c": "1_2", "f": "0"})
        root = ET.fromstring(r.content)
        ns = {"nyaa": "https://nyaa.si/xmlns/nyaa"}
        items = root.findall("./channel/item")
        rows = [{"title": i.findtext("title") or "",
                 "seeders": int(i.findtext("nyaa:seeders", "0", ns) or 0),
                 "size": i.findtext("nyaa:size", "", ns),
                 "hash": bool(i.findtext("nyaa:infoHash", "", ns))} for i in items]
        rows.sort(key=lambda x: -x["seeders"])
        out.append({"source": "nyaa", "query": query, "status": r.status_code, "count": len(rows),
                    "with_hash": sum(1 for x in rows if x["hash"]),
                    "titles": [f'{x["title"][:100]}  [{x["seeders"]} seeds, {x["size"]}]' for x in rows[:8]],
                    "seconds": round(time.monotonic() - t, 2)})
    except Exception as e:
        out.append({"source": "nyaa", "query": query, "error": f"{type(e).__name__}: {str(e)[:150]}"})


def animetosho(http, aid, out, label):
    t = time.monotonic()
    try:
        r = http.get("https://feed.animetosho.org/json", params={"aid": aid})
        items = r.json() if r.status_code == 200 else []
        items = items if isinstance(items, list) else []
        out.append({"source": "animetosho", "query": label, "status": r.status_code, "count": len(items),
                    "keys": sorted(items[0].keys()) if items else [],
                    "titles": [f'{(x.get("title") or "")[:100]}  [{x.get("seeders")} seeds]'
                               for x in items[:8]],
                    "seconds": round(time.monotonic() - t, 2)})
    except Exception as e:
        out.append({"source": "animetosho", "query": label, "error": f"{type(e).__name__}: {str(e)[:150]}"})


def main():
    key = torbox_key()
    tb = httpx.Client(timeout=30, headers={"Authorization": f"Bearer {key}"},
                      follow_redirects=True)
    plain = httpx.Client(timeout=30, follow_redirects=True,
                         headers={"User-Agent": "home-media anime_source_probe (personal research)"})
    report = []
    for c in CASES:
        res = []
        print(f"{c['name']} ...")
        ts, te = c["tmdb_se"]
        rs, re_ = c["real_se"]
        torbox(tb, f"/torrents/tmdb:{c['tmdb']}", {"season": ts, "episode": te}, res,
               f"tmdb:{c['tmdb']} S{ts}E{te} (TMDB numbering)")
        if (rs, re_) != (ts, te):
            torbox(tb, f"/torrents/tmdb:{c['tmdb']}", {"season": rs, "episode": re_}, res,
                   f"tmdb:{c['tmdb']} S{rs}E{re_} (real numbering)")
        torbox(tb, f"/torrents/tvdb:{c['tvdb']}", {"season": rs, "episode": re_}, res,
               f"tvdb:{c['tvdb']} S{rs}E{re_}")
        for idt in ("anilist", "mal", "kitsu", "anidb"):
            torbox(tb, f"/torrents/{idt}:{c[idt]}", {"episode": c["cour_ep"]}, res,
                   f"{idt}:{c[idt]} E{c['cour_ep']}")
        q = f"{c['titles'][0]} S{rs:02d}E{re_:02d}"
        torbox(tb, f"/torrents/search/{urllib.parse.quote(q)}", {}, res, f"search '{q}'")
        for q in (f"{c['titles'][0]} S{rs} - {re_:02d}", f"{c['titles'][0]} - {c['abs']:02d}",
                  f"{c['titles'][0]} S{rs:02d}E{re_:02d}", f"{c['titles'][-1]} - {re_:02d}",
                  f"{c['titles'][1]} S{rs:02d}E{re_:02d}"):
            nyaa(plain, q, res)
            time.sleep(1)  # be gentle with nyaa
        animetosho(plain, c["anidb"], res, f"aid={c['anidb']}")
        report.append({"case": c["name"], "results": res})

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"generated": time.strftime("%Y-%m-%d %H:%M:%S"), "report": report},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print()
    for r in report:
        print(r["case"])
        for x in r["results"]:
            if "error" in x:
                print(f"   {x['source']:10} {x['query'][:52]:52} ERROR {x['error'][:60]}")
            else:
                extra = f" cached {x['cached']}" if "cached" in x else ""
                print(f"   {x['source']:10} {x['query'][:52]:52} HTTP {x['status']} -> {x['count']:3} results{extra}")
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
