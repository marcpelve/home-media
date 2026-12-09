"""Opt-in memory tracing for the backend (review 2026-12-08 §4).

Off by default: tracemalloc itself costs memory and CPU. Turn it on by
starting the app with HM_TRACEMALLOC=1 in its environment, e.g. from cmd:

    set HM_TRACEMALLOC=1
    "C:\\Program Files\\Home Media\\Home Media.exe"

(the shell passes its environment to the backend). Then backend.log gets,
one minute after launch and every HM_TRACEMALLOC_MINUTES (default 10) after:
- the Python heap now and at its peak;
- the 15 source lines holding the most memory;
- the 10 lines that grew most since the first report, which is what to look
  at for something that grows with use.

It only sees memory Python allocates. Native memory (OpenSSL, thread stacks,
the C heap kept after a burst of threads) doesn't show, so compare it with
measure.ps1's working set: a working set that grows while these lines stay
flat points at the native side.
"""

from __future__ import annotations

import asyncio
import logging
import os
import tracemalloc

log = logging.getLogger("app.memtrace")

FIRST_REPORT_S = 60
TOP_LINES = 15
TOP_GROWTH = 10


def enabled() -> bool:
    return os.environ.get("HM_TRACEMALLOC", "").strip().lower() in ("1", "true", "yes", "on")


def interval_s() -> float:
    try:
        minutes = float(os.environ.get("HM_TRACEMALLOC_MINUTES", "10"))
    except ValueError:
        minutes = 10.0
    return max(1.0, minutes) * 60


def start() -> bool:
    """Start tracing if HM_TRACEMALLOC asks for it. Returns whether it's on."""
    if not enabled():
        return False
    if not tracemalloc.is_tracing():
        tracemalloc.start(1)
    log.info("memtrace: tracemalloc on, report every %.0f min", interval_s() / 60)
    return True


def _snapshot() -> tracemalloc.Snapshot:
    return tracemalloc.take_snapshot().filter_traces((
        tracemalloc.Filter(False, tracemalloc.__file__),
        tracemalloc.Filter(False, "<frozen importlib._bootstrap>"),
    ))


def _fmt(stat) -> str:
    frame = stat.traceback[0]
    return f"{stat.size / 1024:9.1f} KB {stat.count:7d} blocks  {frame.filename}:{frame.lineno}"


def report(snap: tracemalloc.Snapshot, baseline: tracemalloc.Snapshot | None) -> str:
    """The text of one report (also used by the tests)."""
    current, peak = tracemalloc.get_traced_memory()
    lines = [f"memtrace: Python heap {current / 1048576:.1f} MB, peak {peak / 1048576:.1f} MB"]
    lines.append(f"memtrace: top {TOP_LINES} lines")
    lines += ["  " + _fmt(s) for s in snap.statistics("lineno")[:TOP_LINES]]
    if baseline is not None:
        grown = [d for d in snap.compare_to(baseline, "lineno") if d.size_diff > 0][:TOP_GROWTH]
        lines.append(f"memtrace: most growth since the first report ({len(grown)} lines)")
        for d in grown:
            frame = d.traceback[0]
            lines.append(f"  {d.size_diff / 1024:+9.1f} KB {d.count_diff:+7d} blocks  "
                         f"{frame.filename}:{frame.lineno}")
    return "\n".join(lines)


async def run() -> None:
    """Background task: log a report a minute after launch, then on the
    interval. Never raises (except cancellation at shutdown)."""
    baseline = None
    await asyncio.sleep(FIRST_REPORT_S)
    while True:
        try:
            snap = await asyncio.to_thread(_snapshot)
            log.info("%s", report(snap, baseline))
            if baseline is None:
                baseline = snap
        except asyncio.CancelledError:
            raise
        except Exception as e:  # a report must never take the backend down
            log.warning("memtrace: report failed: %s", e)
        await asyncio.sleep(interval_s())
