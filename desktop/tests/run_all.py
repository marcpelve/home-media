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

Tests run JOBS at a time (each is its own browser): one after another they
took ~2.5 min of every build-test.bat run. HM_TEST_JOBS=1 runs them one by
one again (to rule out interference when chasing a flaky test).

Several tests wait fixed times (debounces, the 1.4 s hold), so with four
browsers at once a loaded PC can make one miss: smoke_context_menu did on
the dev PC (2026-12-09), smoke_settings here with six. A test that fails in
the parallel run is run again on its own; passing then counts, and the
summary names it as "passed alone" so a test that keeps needing it can be
fixed. A real regression fails both times.

Needs Playwright once per Python:
  python -m pip install playwright
  python -m playwright install chromium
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
JOBS = max(1, int(os.environ.get("HM_TEST_JOBS") or min(4, os.cpu_count() or 1)))


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # the access log would drown the results
        pass


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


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
        out = (e.stdout or "") + (e.stderr or "")
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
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
    server, url = serve()
    print(f"Serving {SRC_DIR} at {url}, {JOBS} test(s) at a time")
    results = []
    started = time.monotonic()
    try:
        with ThreadPoolExecutor(max_workers=JOBS) as pool:
            futures = {pool.submit(run_one, t, url): t for t in tests}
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
        if retry and JOBS > 1:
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
