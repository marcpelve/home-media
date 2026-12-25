"""Headless browser test of the launch path (v0.3.1 startup work).

What it checks:
- Home's rows are drawn while the five status checks are still unanswered;
  the missing-key note and the status dots fill in once they answer.
- After the backend's Drive pull at launch finishes with changes, Continue
  Watching is refreshed once (added at the top when it wasn't there yet).
- A pull with no changes doesn't re-fetch Continue Watching.
- One startup timing report is posted, with whole milliseconds.
- A database that was put back at this start is said once, after Home is
  drawn, with the date of the copy.
- A backend that takes the request but never answers ends in "Backend didn't
  start." after 20 s; Retry then finds one that does.

Fully faked: every backend call is answered in the browser and the Tauri
bridge is a stub, so no backend, DB or keys are needed.

  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  python desktop/tests/smoke_startup.py

HM_FRONTEND overrides the frontend URL (run_all.py sets it).
"""
import json
import os
import sys

from playwright.sync_api import sync_playwright

from hm_fakes import freeze, settle, wait_until

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []

TAURI_STUB = """
window.__TAURI_INTERNALS__ = {
  invoke: (cmd) => Promise.resolve(cmd === "app_get_version" ? "0.0.0" : null),
};
"""

STATUS_PATHS = {"/tmdb/status", "/sources/status", "/drive/status"}
POPULAR = {"movie": [{"id": 1, "title": "Film", "poster_path": "/p.jpg"}], "tv": []}
WATCHED = {"items": [{"title_id": 5, "title": "Synced Show", "type": "tv", "poster": None,
                      "position_ms": 60000, "duration_ms": 2700000, "completed": False,
                      "season": 1, "episode": 2}]}


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


class Fake:
    def __init__(self, changed):
        self.changed = changed
        self.calls = []
        self.held = []          # status requests kept unanswered
        self.hold_status = True
        self.startup_polls = 0
        self.hang = False       # /health is never answered
        self.database = None    # /health: the database was put back

    def release(self):
        self.hold_status = False
        for r in self.held:
            try:
                r.fulfill(json={"configured": False, "authenticated": False,
                                "needs_reconnect": False})
            except Exception:
                pass
        self.held = []

    def route(self, r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        method = r.request.method
        self.calls.append((method, path, r.request.post_data))
        if path == "/health" and self.hang:
            return
        if path == "/health" and self.database:
            return r.fulfill(json={"status": "ok", "app": "home-media", "database": self.database})
        if path in STATUS_PATHS:
            if self.hold_status:
                self.held.append(r)
                return
            return r.fulfill(json={"configured": False, "authenticated": False,
                                   "needs_reconnect": False})
        if path == "/sync/startup":
            self.startup_polls += 1
            done = self.startup_polls >= 2
            return r.fulfill(json={"done": done, "connected": True,
                                   "changed": self.changed if done else 0, "error": None})
        if path == "/watch":
            # The pulled progress shows up only once the pull is done.
            return r.fulfill(json=WATCHED if self.startup_polls >= 2 and self.changed else {"items": []})
        if path in ("/tmdb/popular", "/tmdb/latest"):
            return r.fulfill(json=POPULAR if path == "/tmdb/popular" else {"movie": [], "tv": []})
        if path == "/tmdb/home":
            return r.fulfill(json={"results": []})
        if path == "/tmdb/recommendations":
            return r.fulfill(json={"for_you": {}, "because": {}})
        if path == "/downloads":
            return r.fulfill(json={"downloads": []})
        return r.fulfill(json={})

    def count(self, method, path):
        return sum(1 for c in self.calls if c[0] == method and c[1] == path)


def open_page(browser, fake):
    page = browser.new_page()
    page.add_init_script(TAURI_STUB)
    page.route("http://127.0.0.1:8790/**", fake.route)
    page.route("https://image.tmdb.org/**", lambda r: r.abort())
    page.clock.install()
    page.goto(FRONTEND)
    return page


def row_titles(page):
    return [t.strip() for t in page.locator("#app .row h2").all_text_contents()]


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # Pull with changes.
        fake = Fake(changed=2)
        page = open_page(browser, fake)
        page.wait_for_selector("#app .row")
        check("rows drawn while status checks are unanswered",
              fake.hold_status and "Popular" in row_titles(page), str(row_titles(page)))
        check("no missing-key note yet", page.locator(".svc-note").count() == 0)
        fake.release()
        page.wait_for_selector(".svc-note")
        check("missing-key note added after the status answers", True)
        # The page asks once a second whether the pull is done.
        for n in (1, 2):
            page.clock.run_for(1000)
            wait_until(page, lambda: fake.startup_polls >= n)
        page.wait_for_function(
            "[...document.querySelectorAll('#app .row h2')].some(h => h.textContent === 'Continue Watching')")
        titles = row_titles(page)
        check("pulled progress adds Continue Watching at the top",
              titles[:1] == ["Continue Watching"], str(titles))
        wait_until(page, lambda: fake.count("POST", "/startup-timing"))
        settle(page)
        timings = [json.loads(c[2]) for c in fake.calls
                   if c[0] == "POST" and c[1] == "/startup-timing"]
        check("one startup timing report", len(timings) == 1, str(timings))
        t = timings[0] if timings else {}
        check("timing is whole ms, Home after backend",
              isinstance(t.get("backend_ms"), int) and isinstance(t.get("home_ms"), int)
              and t["home_ms"] >= t["backend_ms"] >= 0, str(t))
        page.close()

        # Pull without changes: no second /watch.
        fake = Fake(changed=0)
        page = open_page(browser, fake)
        page.wait_for_selector("#app .row")
        fake.release()
        # Two asks and the pull is done; then it has no reason to ask again.
        for _ in range(4):
            page.clock.run_for(1000)
            settle(page)
        check("pull finished", fake.startup_polls == 2, str(fake.startup_polls))
        check("no refresh when nothing changed", fake.count("GET", "/watch") == 1,
              str(fake.count("GET", "/watch")))
        page.close()

        # A database that was put back, from a copy or without one.
        for repair, words in (({"reason": "damaged", "copy": "2026-12-24"}, ["damaged", "December 24", "Google Drive"]),
                              ({"reason": "missing", "copy": "2026-12-03"}, ["couldn't find", "December 3"]),
                              ({"reason": "damaged", "copy": None}, ["no copy", "starts empty", "Accounts"])):
            fake = Fake(changed=0)
            fake.database = repair
            fake.release()
            page = open_page(browser, fake)
            said = []
            page.on("dialog", lambda d: (said.append(d.message), d.accept()))
            wait_until(page, lambda: said)
            settle(page)
            check("Home is there", page.locator("#app .row").count() > 0)
            check(f"says what happened to the database ({repair['reason']}, {repair['copy']})",
                  len(said) == 1 and all(w in said[0] for w in words), str(said))
            page.close()

        # A backend that hangs: the request is taken but never answered.
        fake = Fake(changed=0)
        fake.hang = True
        page = open_page(browser, fake)
        wait_until(page, lambda: fake.count("GET", "/health"))
        freeze(page)
        page.clock.run_for(10_000)
        settle(page)
        check("still starting after 10 s and more", page.locator(".boot").inner_text() == "Starting...",
              page.locator(".boot").inner_text())
        page.clock.run_for(12_000)
        page.wait_for_selector(".boot .btn")
        check("says so after 20 s", "Backend didn't start." in page.locator(".boot").inner_text())
        asked = fake.count("GET", "/health")
        check("one request waited all that time", asked == 1, str(asked))
        fake.hang = False
        page.keyboard.press("Enter")  # Retry has the highlight
        page.wait_for_selector("#app .row")
        check("Retry gets to Home", page.locator(".boot").count() == 0)
        page.close()

        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
