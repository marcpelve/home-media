"""Time Continue Watching, old way vs new way (v0.3.0 item 10).

Runs the backend's continue_watching() against a COPY of your database, so
your real data and TMDB cache are never touched:
  - old: one title at a time, each TV title also fetching its IMDb id
    (concurrency=1, need_imdb=True), as before 0.3.0;
  - new: up to 4 titles at a time, no IMDb lookup (the 0.3.0 default).
Each is timed cold (the copy's cached TMDB title details deleted first, so
every title goes to TMDB) and warm (straight after, from the cache), three
runs of each. The result decides whether the change stays: the cold load
must be clearly faster and the warm load no slower.

Close Home Media first (the copy should not be taken mid-write), then from
the repo root on the dev PC:

  backend\\.venv\\Scripts\\python scripts\\measure_home.py
  backend\\.venv\\Scripts\\python scripts\\measure_home.py --db D:\\other\\home_media.db --runs 5

It needs the TMDB key saved in the app (it's read from the copy). It
prints a table, and nothing secret. The copy is deleted at the end.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.routers.library import continue_watching  # noqa: E402
from app.tmdb import TmdbClient  # noqa: E402

MODES = {"old": {"concurrency": 1, "need_imdb": True},
         "new": {"concurrency": 4, "need_imdb": False}}


def default_db() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "HomeMedia" / "home_media.db"


def copy_db(src: Path, dst: Path) -> None:
    """A consistent copy through SQLite's backup API (WAL included)."""
    with sqlite3.connect(f"file:{src}?mode=ro", uri=True) as s, sqlite3.connect(dst) as d:
        s.backup(d)


def clear_title_cache(db: Path) -> int:
    """Delete cached title details (tv/<id>, movie/<id> and their
    external_ids) from the copy, so the next run is cold."""
    with sqlite3.connect(db) as conn:
        n = conn.execute("DELETE FROM tmdb_cache WHERE path LIKE 'tv/%' "
                         "OR path LIKE 'movie/%'").rowcount
        conn.commit()
    return n


async def one_run(db: Path, mode: str) -> tuple[float, int, int]:
    """(milliseconds, cards, TMDB requests) for one call."""
    async with TmdbClient(token="", db_path=db) as client:
        if not client.is_configured():
            sys.exit("No TMDB key in this database: add it in Settings > Accounts first.")
        start = time.perf_counter()
        items = await continue_watching(str(db), client, **MODES[mode])
        ms = (time.perf_counter() - start) * 1000
        return ms, len(items), client.network_fetches


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", type=Path, default=default_db(), help="database to copy")
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()
    if not args.db.exists():
        sys.exit(f"No database at {args.db}")

    tmp = Path(tempfile.mkdtemp(prefix="hm-measure-home-"))
    try:
        db = tmp / "home_media.db"
        copy_db(args.db, db)
        print(f"Copied {args.db} -> {db}")
        results = {(m, t): [] for m in MODES for t in ("cold", "warm")}
        info = {}
        for r in range(1, args.runs + 1):
            # Alternate which mode goes first, so neither always gets the
            # warmer network or disk.
            for mode in (("old", "new") if r % 2 else ("new", "old")):
                clear_title_cache(db)
                cold = asyncio.run(one_run(db, mode))
                warm = asyncio.run(one_run(db, mode))
                results[(mode, "cold")].append(cold[0])
                results[(mode, "warm")].append(warm[0])
                info[mode] = (cold[1], cold[2], warm[2])
                print(f"run {r} {mode}: cold {cold[0]:7.0f} ms ({cold[2]} requests), "
                      f"warm {warm[0]:6.0f} ms ({warm[2]} requests), {cold[1]} cards")

        print()
        print(f"{'':6}{'cold median':>14}{'warm median':>14}{'cards':>8}{'cold requests':>16}")
        for mode in MODES:
            c = statistics.median(results[(mode, "cold")])
            w = statistics.median(results[(mode, "warm")])
            cards, creq, _ = info[mode]
            print(f"{mode:6}{c:>11.0f} ms{w:>11.0f} ms{cards:>8}{creq:>16}")
        oc, nc = (statistics.median(results[(m, "cold")]) for m in ("old", "new"))
        ow, nw = (statistics.median(results[(m, "warm")]) for m in ("old", "new"))
        print()
        print(f"Cold: new is {oc / nc:.1f}x as fast as old ({oc - nc:+.0f} ms saved)." if nc else "")
        print(f"Warm: new {nw:.0f} ms vs old {ow:.0f} ms.")
        if info["old"][0] != info["new"][0]:
            print("WARNING: old and new gave a different number of cards.")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
