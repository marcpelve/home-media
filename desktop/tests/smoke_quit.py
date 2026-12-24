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

The hung-sync case runs on Playwright's clock, so its 15 s timeout takes no
time. Exit code 0 when every check passes.
"""
import os
import sys

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from hm_fakes import freeze, settle, wait_for_home, wait_until

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []

# Records invoke() calls in window.__invokes.
TAURI_STUB = """
window.__invokes = [];
window.__TAURI_INTERNALS__ = {
  invoke: (cmd, args) => {
    window.__invokes.push({cmd});
    return Promise.resolve(cmd === "app_get_version" ? "0.0.0" : null);
  },
};
"""


QUIT_ASKED = "window.__invokes.some(i => i.cmd === 'quit_app')"


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


SYNCED = {"pushed": 1, "pulled": 0, "error": None}


def run_case(browser, *, confirm, hold_sync=False, trigger="power", downloads=()):
    """trigger: "power" clicks the button, "close" is the window's X (the
    shell calls window.__quitFromShell). downloads: statuses listed by
    /downloads. hold_sync: /sync is kept unanswered in page._held, and the
    page's clock runs only when the test says so."""
    calls = []
    held = []
    page = browser.new_page()
    page.add_init_script(TAURI_STUB)
    page.add_init_script(
        "window.__confirms = [];"
        f"window.confirm = (m) => {{ window.__confirms.push(m); return {'true' if confirm else 'false'}; }};")

    def route(r):
        full = r.request.url.split("8790", 1)[1]
        path = full.split("?")[0]
        if r.request.method == "POST":
            calls.append((path, full))
        if path == "/downloads":
            return r.fulfill(json={"downloads": [
                {"id": i, "status": st} for i, st in enumerate(downloads)]})
        if path == "/sync" and r.request.method == "POST":
            if hold_sync:
                held.append(r)
                return
            return r.fulfill(json=SYNCED)
        if path == "/play/quit":
            return r.fulfill(json={"stopped": True})
        if path in ("/tmdb/popular", "/tmdb/latest"):
            return r.fulfill(json={"movie": [], "tv": []})
        if path in ("/watch/continue", "/library"):
            return r.fulfill(json={"items": []})
        return r.fulfill(json={})

    page.route("http://127.0.0.1:8790/**", route)
    if hold_sync:
        page.clock.install()
    page.goto(FRONTEND)
    wait_for_home(page)
    if hold_sync:
        freeze(page)
    if trigger == "close":
        page.evaluate("() => window.__quitFromShell()")
    else:
        page.click("#power")
    page._held = held
    return page, calls


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # Cancel: nothing happens.
        page, calls = run_case(browser, confirm=False)
        page.wait_for_function("window.__confirms.length")
        settle(page)
        cls = page.get_attribute("#power", "class") or ""
        inv = page.evaluate("window.__invokes.map(i => i.cmd)")
        check("cancel: no pulse", "syncing" not in cls, cls)
        check("cancel: no quit/sync calls",
              not any(c[0] in ("/sync", "/play/quit") for c in calls), str(calls))
        check("cancel: quit_app not invoked", "quit_app" not in inv, str(inv))
        page.close()

        # Confirm: stop mpv -> sync -> quit_app, in that order.
        # The sync is held, so the pulse and the second click are during it.
        page, calls = run_case(browser, confirm=True, hold_sync=True)
        wait_until(page, lambda: page._held)
        cls = page.get_attribute("#power", "class") or ""
        check("confirm: pulse while syncing", page._held and "syncing" in cls, cls)
        page.click("#power")  # second click while quitting
        settle(page)
        for r in page._held:
            r.fulfill(json=SYNCED)
        page.wait_for_function(QUIT_ASKED)
        settle(page)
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
        # Both sides of its 15 s.
        page, calls = run_case(browser, confirm=True, hold_sync=True)
        wait_until(page, lambda: page._held)
        page.clock.run_for(14_000)
        settle(page)
        check("hung sync: waits for the sync first", page._held and not page.evaluate(QUIT_ASKED))
        page.clock.run_for(1_000)
        try:
            page.wait_for_function(QUIT_ASKED, timeout=15000)
            quit_ok = True
        except PlaywrightTimeout:
            quit_ok = False
        check("hung sync: quits after the timeout", quit_ok)
        for r in page._held:  # release it so closing the page is clean
            r.abort()
        page.close()

        # The window's X: no question, reason=close, same order.
        page, calls = run_case(browser, confirm=True, trigger="close")
        page.wait_for_function(QUIT_ASKED)
        confirms = page.evaluate("window.__confirms")
        check("close: no question asked", confirms == [], str(confirms))
        syncs = [c[1] for c in calls if c[0] == "/sync"]
        check("close: syncs with reason=close", syncs == ["/sync?reason=close"], str(syncs))
        paths = [c[0] for c in calls]
        check("close: mpv stopped before sync",
              "/play/quit" in paths and paths.index("/play/quit") < paths.index("/sync"),
              str(paths))
        page.close()

        # The X with a download running: asks, and No keeps the app open.
        page, calls = run_case(browser, confirm=False, trigger="close",
                               downloads=("downloading", "completed"))
        page.wait_for_function("window.__confirms.length")
        settle(page)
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
        page.wait_for_function("window.__confirms.length")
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
