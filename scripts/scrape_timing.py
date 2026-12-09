"""scrape_timing.py - how long each source provider takes, and what it finds.

Opening the source list took ~8 s for a movie or show and 15-20 s for an
anime episode (Blue Box S2E3, 2026-12-08). A list waits for its slowest
provider, so this times every Cocoscrapers provider (and the nyaa search
for anime) on a few real titles, and counts what each one contributes after
the app's filters (1080p and up, enough seeders). The result decides which
providers are worth waiting for.

It runs the backend's own scraping code from this checkout, like a search
in the app, and changes nothing (Cocoscrapers keeps its usual cache under
%LOCALAPPDATA%). No keys needed. Output: a table per title, plus
%LOCALAPPDATA%\\HomeMedia\\logs\\scrape_timing.json. Takes a few minutes.

From the checkout that has the branch (e.g. C:\\ai\\repos\\home-media-test):
  C:\\ai\\repos\\home-media\\backend\\.venv\\Scripts\\python scripts\\scrape_timing.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app import anime_sources  # noqa: E402
from app import coco_driver as cd  # noqa: E402

CASES = [
    ("movie: Dune Part Two", cd.build_movie_data("Dune: Part Two", "2024", "tt15239678"), None),
    ("show: The Rookie S07E01", cd.build_tv_data("The Rookie", "2018", "tt7587890", 7, 1), None),
    ("show: Severance S02E01", cd.build_tv_data("Severance", "2022", "tt11280740", 2, 1), None),
    ("anime: Blue Box S02E03", cd.build_tv_data("Blue Box", "2024", "tt32639706", 2, 3),
     (["Ao no Hako", "Blue Box"], {"display": (2, 3), "absolute": 28, "tmdb": (1, 28)})),
    ("anime: Jujutsu Kaisen S02E01", cd.build_tv_data("JUJUTSU KAISEN", "2020", "tt12343534", 2, 1),
     (["Jujutsu Kaisen", "JUJUTSU KAISEN"], {"display": (2, 1), "absolute": 25, "tmdb": (1, 25)})),
]


def useful(raw: list[dict]) -> int:
    """How many of a provider's results survive the app's filters."""
    n = 0
    for r in raw:
        if not r.get("hash"):
            continue
        if cd._quality_rank(r.get("quality", "SD")) >= cd.MIN_QUALITY_RANK \
                and cd._as_int(r.get("seeders", 0)) >= cd.MIN_SEEDERS:
            n += 1
    return n


def time_providers(data: dict) -> tuple[list[dict], float]:
    providers = cd._provider_list()
    started = time.monotonic()

    def one(name, cls):
        t = time.monotonic()
        error = None
        try:
            raw = cls().sources(data, {}) or []
        except Exception as e:
            raw, error = [], f"{type(e).__name__}: {str(e)[:80]}"
        return {"provider": name, "seconds": round(time.monotonic() - t, 2),
                "results": len(raw), "useful": useful(raw),
                "hashes": sorted({str(r.get("hash", "")).lower() for r in raw if r.get("hash")}),
                "error": error}

    with ThreadPoolExecutor(max_workers=len(providers)) as pool:
        rows = list(pool.map(lambda p: one(*p), providers))
    return rows, round(time.monotonic() - started, 2)


def main():
    report = []
    for label, data, anime in CASES:
        print(f"{label} ...", flush=True)
        rows, wall = time_providers(data)
        entry = {"case": label, "wall_seconds": wall, "providers": rows}
        if anime:
            t = time.monotonic()
            found = asyncio.run(anime_sources.search(anime[0], anime[1], cd._parse_capabilities))
            entry["nyaa"] = {"seconds": round(time.monotonic() - t, 2), "useful": len(found)}
        report.append(entry)

    out = Path(os.environ.get("LOCALAPPDATA", ".")) / "HomeMedia" / "logs" / "scrape_timing.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1), encoding="utf-8")

    for e in report:
        print(f"\n{e['case']}: all providers done after {e['wall_seconds']} s"
              + (f"; nyaa {e['nyaa']['seconds']} s, {e['nyaa']['useful']} useful" if "nyaa" in e else ""))
        print(f"   {'provider':18} {'seconds':>7} {'results':>7} {'useful':>6}  error")
        for r in sorted(e["providers"], key=lambda r: -r["seconds"]):
            print(f"   {r['provider']:18} {r['seconds']:7.1f} {r['results']:7d} {r['useful']:6d}  {r['error'] or ''}")
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
