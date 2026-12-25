"""Run every desktop/tests/smoke_*.py against the frontend source.

Serves desktop/src on a free local port in a thread, runs each smoke test as
a subprocess with HM_FRONTEND pointing at it, and prints a summary. Exit
code 0 only when every test passes. scripts\\build-test.bat runs this after
the backend tests.

  python desktop/tests/run_all.py            # all tests
  python desktop/tests/run_all.py quit menu  # only tests whose name contains a word

The tests fake the backend in the browser, so nothing else needs to run.
A test that needs a real dev backend declares `REQUIRES_DEV_BACKEND = True`
and is skipped here. Each test gets TEST_TIMEOUT_S; a hung test is killed
and counted as a failure.

Several tests run at a time, each with its own browser: half the logical
cores, at most 8, and at least 4 (or every core, on a PC with fewer than 4).
Half, because a test hardly waits any more and is Python, Node and several
Chromium processes, so it needs more than one core: on 2 cores the whole run
took 59 s one at a time, 45 s with 2 and 47 s with 4 (2026-12-24). It also
leaves the PC usable meanwhile. More than 8 gains little: by then the longest
test decides when the run ends. HM_TEST_JOBS sets another number: 1 runs them
one by one, to rule out interference when chasing a flaky test.

The longest tests start first (LONGEST_FIRST), so that one doesn't start last
and run on alone.

The tests wait for things to happen, not for fixed times (hm_fakes.py says
how), so a loaded PC doesn't make them fail. In case one still does, a test that fails in the parallel
run is run again on its own; passing then counts, and the summary names it as
"only when run alone" so a test that keeps needing it can be fixed. A real
regression fails both times.

Needs Playwright once per Python:
  python -m pip install -r backend/requirements-dev.txt
  python -m playwright install --only-shell chromium
"""
from __future__ import annotations

import functools
import http.server
import os
import re
import socketserver
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SRC_DIR = TESTS_DIR.parent / "src"
TEST_TIMEOUT_S = 120

# By time alone (2026-12-24). A test that isn't listed starts before these:
# nobody knows yet how long it takes. Being out of date only costs some time.
LONGEST_FIRST = (
    "smoke_one_click",
    "smoke_settings",
    "smoke_leaving_pages",
    "smoke_build_info",
    "smoke_quit",
    "smoke_context_menu",
    "smoke_downloads_highlight",
    "smoke_play_feedback",
    "smoke_picker_keys",
    "smoke_continued_numbers",
    "smoke_source_cache",
    "smoke_nowplaying",
    "smoke_sync_panel",
    "smoke_recommendations",
    "smoke_anime_seasons",
    "smoke_anime_tab",
    "smoke_downloads",
    "smoke_airdates",
    "smoke_card_status",
    "smoke_startup",
)


def default_jobs(cores: int) -> int:
    return min(8, max(cores // 2, min(4, cores)))


def start_order(path: Path) -> int:
    return LONGEST_FIRST.index(path.stem) if path.stem in LONGEST_FIRST else -1


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # the access log would drown the results
        pass


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    # Connections that may wait to be accepted. Python's 5 isn't enough for
    # several browsers starting at once, and Windows refuses the rest: a page
    # then misses a script and its test sits out its time limit.
    request_queue_size = 128


def serve() -> tuple[_Server, str]:
    """Serve desktop/src on 127.0.0.1 at a free port (port 0)."""
    handler = functools.partial(_QuietHandler, directory=str(SRC_DIR))
    server = _Server(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/index.html"


def needs_dev_backend(path: Path) -> bool:
    return re.search(r"^REQUIRES_DEV_BACKEND\s*=\s*True", path.read_text(encoding="utf-8"),
                     re.M) is not None


def last_line(text: str) -> str:
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def run_one(path: Path, url: str) -> tuple[str, str, float, str]:
    """Returns (status, summary, seconds, output). status: pass/fail/skip."""
    if needs_dev_backend(path):
        return "skip", "needs a dev backend", 0.0, ""
    env = dict(os.environ, HM_FRONTEND=url, PYTHONIOENCODING="utf-8")
    start = time.monotonic()
    try:
        proc = subprocess.run([sys.executable, str(path)], env=env, cwd=str(TESTS_DIR.parent.parent),
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=TEST_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:
        # Bytes here, whatever text= says.
        out = "".join(o.decode(errors="replace") if isinstance(o, bytes) else o or ""
                      for o in (e.stdout, e.stderr))
        return "fail", f"timed out after {TEST_TIMEOUT_S} s", time.monotonic() - start, out
    secs = time.monotonic() - start
    out = proc.stdout + proc.stderr
    summary = last_line(proc.stdout) or last_line(proc.stderr)
    return ("pass" if proc.returncode == 0 else "fail"), summary, secs, out


def main(argv: list[str]) -> int:
    tests = sorted(TESTS_DIR.glob("smoke_*.py"))
    if argv:
        tests = [t for t in tests if any(w in t.stem for w in argv)]
    if not tests:
        print("No smoke tests found.")
        return 1
    jobs = min(len(tests), max(1, int(os.environ.get("HM_TEST_JOBS") or default_jobs(os.cpu_count() or 1))))
    server, url = serve()
    print(f"Serving {SRC_DIR} at {url}, {jobs} test(s) at a time")
    results = []
    started = time.monotonic()
    try:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = {pool.submit(run_one, t, url): t for t in sorted(tests, key=start_order)}
            for fut in as_completed(futures):
                t = futures[fut]
                status, summary, secs, out = fut.result()
                results.append((t.stem, status))
                print(f"{status.upper():4}  {t.stem}  ({summary}, {secs:.0f} s)", flush=True)
                if status == "fail":
                    # Show the failing checks (and any traceback), not the passes.
                    shown = [ln for ln in out.splitlines() if not ln.startswith("PASS ")]
                    print("      " + "\n      ".join(shown[-40:]), flush=True)
        retry = [t for t in tests if (t.stem, "fail") in results]
        if retry and jobs > 1:
            print(f"Running {len(retry)} failed test(s) again, one at a time:", flush=True)
            for t in retry:
                status, summary, secs, out = run_one(t, url)
                print(f"{status.upper():4}  {t.stem}  alone ({summary}, {secs:.0f} s)", flush=True)
                if status == "pass":
                    results[results.index((t.stem, "fail"))] = (t.stem, "alone")
                else:
                    shown = [ln for ln in out.splitlines() if not ln.startswith("PASS ")]
                    print("      " + "\n      ".join(shown[-40:]), flush=True)
    finally:
        server.shutdown()
    print(f"({time.monotonic() - started:.0f} s in all)")
    alone = [n for n, s in results if s == "alone"]
    passed = sum(1 for _, s in results if s in ("pass", "alone"))
    failed = [n for n, s in results if s == "fail"]
    skipped = [n for n, s in results if s == "skip"]
    line = f"Browser tests: {passed} passed"
    if alone:
        line += f" ({', '.join(alone)} only when run alone)"
    if failed:
        line += f", {len(failed)} failed ({', '.join(failed)})"
    if skipped:
        line += f", {len(skipped)} skipped ({', '.join(skipped)})"
    print(line)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
