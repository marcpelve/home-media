"""Headless browser test of the power button (Sync and quit).

What it checks: Cancel leaves the app as it was (no pulse, no calls);
confirming saves nothing extra, stops mpv, runs one cloud sync and only then
asks the shell to quit (quit_app); a sync that never answers still quits
after the timeout; a second click while quitting does nothing.

Fully faked: every backend call is answered in the browser and the Tauri
bridge is a stub that records invoke() calls, so no backend, DB or keys are
needed and nothing is written anywhere.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_quit.py

Takes about 20 s (the hung-sync case waits out the 15 s timeout).
Exit code 0 when every check passes.
"""
import os
import sys
import time

from playwright.sync_api import sync_playwright

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []

# Records invoke() calls in window.__invokes; quit_app also notes the time.
TAURI_STUB = """
window.__invokes = [];
window.__TAURI_INTERNALS__ = {
  invoke: (cmd, args) => {
    window.__invokes.push({cmd, t: Date.now()});
    return Promise.resolve(cmd === "app_get_version" ? "0.0.0" : null);
  },
};
"""


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def run_case(browser, *, confirm, hang_sync=False, trigger="power", downloads=()):
    """trigger: "power" clicks the button, "close" is the window's X (the
    shell calls window.__quitFromShell). downloads: statuses listed by
    /downloads."""
    calls = []
    hung = []
    page = browser.new_page()
    page.add_init_script(TAURI_STUB)
    page.add_init_script(
        "window.__confirms = [];"
        f"window.confirm = (m) => {{ window.__confirms.push(m); return {'true' if confirm else 'false'}; }};")

    def route(r):
        full = r.request.url.split("8790", 1)[1]
        path = full.split("?")[0]
        if r.request.method == "POST":
            calls.append((path, time.monotonic(), full))
        if path == "/downloads":
            return r.fulfill(json={"downloads": [
                {"id": i, "status": st} for i, st in enumerate(downloads)]})
        if path == "/sync" and r.request.method == "POST":
            if hang_sync:
                hung.append(r)  # never answered: the frontend's timeout must fire
                return
            time.sleep(0.3)
            return r.fulfill(json={"pushed": 1, "pulled": 0, "error": None})
        if path == "/play/quit":
            return r.fulfill(json={"stopped": True})
        if path in ("/tmdb/popular", "/tmdb/latest"):
            return r.fulfill(json={"movie": [], "tv": []})
        if path in ("/watch/continue", "/library"):
            return r.fulfill(json={"items": []})
        return r.fulfill(json={})

    page.route("http://127.0.0.1:8790/**", route)
    page.goto(FRONTEND)
    page.wait_for_selector("#power")
    # #power is in index.html; main.js (the last file) may not have run yet (a loaded PC).
    page.wait_for_function("typeof boot === 'function'")
    if trigger == "close":
        page.evaluate("() => window.__quitFromShell()")
    else:
        page.click("#power")
    page._hung = hung
    return page, calls


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # Cancel: nothing happens.
        page, calls = run_case(browser, confirm=False)
        page.wait_for_timeout(500)
        cls = page.get_attribute("#power", "class") or ""
        inv = page.evaluate("window.__invokes.map(i => i.cmd)")
        check("cancel: no pulse", "syncing" not in cls, cls)
        check("cancel: no quit/sync calls",
              not any(c[0] in ("/sync", "/play/quit") for c in calls), str(calls))
        check("cancel: quit_app not invoked", "quit_app" not in inv, str(inv))
        page.close()

        # Confirm: stop mpv -> sync -> quit_app, in that order.
        page, calls = run_case(browser, confirm=True)
        # The pulse starts after the quick /downloads check, not on click.
        try:
            page.wait_for_selector("#power.syncing", timeout=2000)
        except Exception:
            pass
        cls = page.get_attribute("#power", "class") or ""
        check("confirm: pulse while syncing", "syncing" in cls, cls)
        page.click("#power")  # second click while quitting
        page.wait_for_function(
            "window.__invokes.some(i => i.cmd === 'quit_app')", timeout=5000)
        paths = [c[0] for c in calls]
        check("confirm: stops mpv", "/play/quit" in paths, str(paths))
        check("confirm: one sync", paths.count("/sync") == 1, str(paths))
        check("confirm: mpv stopped before sync",
              "/play/quit" in paths and "/sync" in paths
              and paths.index("/play/quit") < paths.index("/sync"), str(paths))
        n_quit = page.evaluate("window.__invokes.filter(i => i.cmd === 'quit_app').length")
        check("confirm: quit_app invoked once", n_quit == 1, str(n_quit))
        page.close()

        # Sync never answers: still quits after the timeout.
        page, calls = run_case(browser, confirm=True, hang_sync=True)
        page.wait_for_timeout(3000)
        early = page.evaluate("window.__invokes.some(i => i.cmd === 'quit_app')")
        check("hung sync: waits for the sync first", not early)
        try:
            page.wait_for_function(
                "window.__invokes.some(i => i.cmd === 'quit_app')", timeout=16000)
            quit_ok = True
        except Exception:
            quit_ok = False
        check("hung sync: quits after the timeout", quit_ok)
        for r in page._hung:  # release it so closing the page is clean
            r.abort()
        page.close()

        # The window's X: no question, reason=close, same order.
        page, calls = run_case(browser, confirm=True, trigger="close")
        page.wait_for_function(
            "window.__invokes.some(i => i.cmd === 'quit_app')", timeout=5000)
        confirms = page.evaluate("window.__confirms")
        check("close: no question asked", confirms == [], str(confirms))
        syncs = [c[2] for c in calls if c[0] == "/sync"]
        check("close: syncs with reason=close", syncs == ["/sync?reason=close"], str(syncs))
        paths = [c[0] for c in calls]
        check("close: mpv stopped before sync",
              "/play/quit" in paths and paths.index("/play/quit") < paths.index("/sync"),
              str(paths))
        page.close()

        # The X with a download running: asks, and No keeps the app open.
        page, calls = run_case(browser, confirm=False, trigger="close",
                               downloads=("downloading", "completed"))
        page.wait_for_timeout(800)
        confirms = page.evaluate("window.__confirms")
        check("close + download: asks first",
              confirms == ["1 download in progress will stop. Quit Home Media?"], str(confirms))
        inv = page.evaluate("window.__invokes.map(i => i.cmd)")
        check("close + download, No: stays open", "quit_app" not in inv, str(inv))
        check("close + download, No: next X asks again (cancel_close)",
              "cancel_close" in inv, str(inv))
        page.close()

        # The power button names the running downloads.
        page, calls = run_case(browser, confirm=False,
                               downloads=("queued", "downloading", "failed"))
        page.wait_for_timeout(800)
        confirms = page.evaluate("window.__confirms")
        check("power + downloads: names them",
              confirms == ["2 downloads in progress will stop. Quit Home Media?"], str(confirms))
        page.close()

        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
