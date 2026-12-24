"""Headless browser test of the Downloads page while it refreshes.

What it checks: the highlighted button stays the same one over refreshes, so
Enter stops the download (or season) you were on; a card that goes away
leaves nothing highlighted, so Enter does nothing until an arrow key picks a
neighbour; a download that fails, Clear all, and Stop turning into Dismiss
keep their highlight; a refresh doesn't switch a button back on while its own
request is out, and an answer that comes late doesn't bring back an older
state; the page doesn't scroll back to the highlight.

Fully faked: every backend call is answered in the browser and the Tauri
bridge is a stub, so no backend, DB or keys are needed and nothing is
written anywhere. The page's clock is Playwright's, so the 3 s between
refreshes take no time.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_downloads_highlight.py

HM_FRONTEND overrides the frontend URL (the test runner serves desktop/src
on a free port). Exit code 0 when every check passes.
"""
import copy
import os
import sys

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []

TAURI_STUB = """
window.__TAURI_INTERNALS__ = {
  invoke: (cmd) => Promise.resolve(cmd === "app_get_version" ? "0.0.0" : null),
};
window.alert = () => {};
"""

# The badge asks for /downloads too (every 10 s): without it, a held request
# is always the page's own.
NO_BADGE_POLL = """
const interval = window.setInterval;
window.setInterval = (f, ...more) => f.name === "updateDlBadgeFromApi" ? 0 : interval(f, ...more);
"""

# What is highlighted, as "card name: button" ("" for nothing).
LIT = """() => {
  const b = document.querySelector("#app .focused");
  if (!b || b !== currentFocus()) return "";
  const card = b.closest(".dl-item");
  return (card ? card.querySelector(".dl-name").textContent + ": " : "") + b.textContent;
}"""


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def film(id, name, **more):
    return {"id": id, "title_id": id, "type": "movie", "season": None, "episode": None,
            "status": "downloading", "error": None, "progress": 0.1, "speed": 1000000,
            "file_path": rf"C:\dl\{name}", "size_bytes": 5000000000, **more}


class Downloads:
    """The Downloads page over a fake backend that removes what it's told to."""

    def __init__(self, browser, **viewport):
        # Beat's progress goes up with every refresh: how a test knows that
        # the page shows the newest answer.
        self.beat = film(99, "Beat")
        self.films = [film(1, "Film A"), film(2, "Film B"), film(3, "Film C"), self.beat]
        self.seasons = [{"id": 1, "title_id": 7, "title": "Show", "label": "Season 1",
                         "total": 9, "started": 1, "skipped": 0, "failed": [],
                         "current": "S01E02: finding sources", "status": "running"}]
        self.deletes = []
        self.hold = None  # "GET" or "DELETE": keep the next one unanswered
        self.held = []
        self.page = page = browser.new_page(**({"viewport": viewport} if viewport else {}))
        page.clock.install()
        page.add_init_script(TAURI_STUB)
        page.add_init_script(NO_BADGE_POLL)
        page.route("http://127.0.0.1:8790/**", self.route)
        page.goto(FRONTEND)
        page.wait_for_function("typeof boot === 'function'")
        # Not before boot() has drawn Home: it would replace the page.
        page.wait_for_selector("#app .cat-tabs")

    def open(self):
        self.page.evaluate("() => navPush('downloads', {})")
        self.page.wait_for_selector(".dl-item")
        self.page.evaluate("""() => {
          window.__cards = {};
          for (const c of document.querySelectorAll(".dl-item")) {
            window.__cards[c.querySelector(".dl-name").textContent] = c;
          }
        }""")
        return self

    def route(self, r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        method = r.request.method
        payload = {}
        if path.startswith("/downloads/") and method == "DELETE":
            self.deletes.append(path)
            self.remove(path)
        elif path == "/downloads":
            payload = copy.deepcopy({"downloads": self.films, "seasons": self.seasons})
        elif path in ("/tmdb/popular", "/tmdb/latest"):
            payload = {"movie": [], "tv": []}
        elif path in ("/watch/continue", "/library"):
            payload = {"items": []}
        if path.startswith("/downloads") and method == self.hold:
            self.hold = None
            self.held.append((r, payload))
            return None
        return r.fulfill(json=payload)

    def remove(self, path):
        id = int(path.rsplit("/", 1)[1])
        if not path.startswith("/downloads/season/"):
            self.films = [f for f in self.films if f["id"] != id]
        elif self.seasons[0]["status"] == "running":
            self.seasons[0].update(status="stopped", current=None)
        else:
            self.seasons = []

    def film(self, name):
        return next(f for f in self.films if f["file_path"].endswith(name))

    def wait(self, js, arg=None):
        try:
            self.page.wait_for_function(js, arg=arg, timeout=10000)
            return True
        except PlaywrightTimeout:
            return False

    def wait_held(self, n=1):
        for _ in range(500):
            if len(self.held) >= n:
                return
            self.page.wait_for_timeout(20)
        raise AssertionError("the request to hold never came")

    def release(self):
        """Answer the oldest held request, and wait until the page has read it."""
        r, payload = self.held.pop(0)
        with self.page.expect_event("requestfinished", lambda q: q == r.request):
            r.fulfill(json=payload)
        # Its .json() may still be running: one more round trip comes after it.
        self.page.evaluate("async () => { for (let i = 0; i < 3; i++) await api('/health'); }")

    def refresh(self, times=1):
        """Let refreshes pass, each with new progress everywhere."""
        for _ in range(times):
            for f in self.films:
                if f["status"] == "downloading":
                    f["progress"] = round(f["progress"] + 0.02, 2)
            self.page.clock.run_for(3000)
            self.wait_beat()

    def wait_beat(self):
        pct = f"{round(self.beat['progress'] * 100)}%"
        if not self.wait("""(pct) => [...document.querySelectorAll(".dl-item")].some((c) =>
                c.querySelector(".dl-name").textContent === "Beat"
                && c.querySelector(".dl-pct").textContent.startsWith(pct))""", pct):
            raise AssertionError(f"the page never showed Beat at {pct}")

    def lit(self):
        return self.page.evaluate(LIT)

    def highlight(self, want):
        """Go to a button with the arrow keys: down the page, then back up."""
        for key in ["ArrowDown"] * 12 + ["ArrowUp"] * 12:
            if self.lit() == want:
                return
            self.page.keyboard.press(key)
        raise AssertionError(f"no way to {want!r} with the arrow keys, at {self.lit()!r}")

    def enter(self):
        """Press Enter, and return what it asked the backend to remove."""
        before = len(self.deletes)
        self.page.keyboard.press("Enter")
        # A request it sent is answered before this one.
        self.page.evaluate("() => api('/health')")
        return self.deletes[before:]

    def same_card(self, name):
        return self.page.evaluate("""(name) => [...document.querySelectorAll(".dl-item")]
          .some((c) => c === window.__cards[name] && c.querySelector(".dl-name").textContent === name)""", name)

    def names(self):
        return self.page.locator(".dl-item .dl-name").all_text_contents()

    def gone(self, name):
        return self.wait("""(name) => ![...document.querySelectorAll(".dl-item .dl-name")]
          .some((n) => n.textContent === name)""", name)


SEASON = "Show \u00b7 Season 1"


def film_cancel(d):
    d.highlight("Film B: Cancel")
    d.refresh(3)
    check("film: Cancel still highlighted after refreshes", d.lit() == "Film B: Cancel", d.lit())
    check("film: the cards are the same ones",
          all(d.same_card(n) for n in ("Film A", "Film B", "Beat", SEASON)))
    check("film: its progress moved on",
          d.page.inner_text(".dl-item:has-text('Film B') .dl-pct").startswith("16%"))
    sent = d.enter()
    check("film: Enter cancels that film only", sent == ["/downloads/2"], sent)
    check("film: its card goes", d.gone("Film B"), d.names())
    check("film: nothing highlighted then", d.lit() == "", d.lit())
    sent = d.enter()
    check("film: a second Enter does nothing", sent == [], sent)
    d.page.keyboard.press("ArrowDown")
    check("film: Down goes to the card that took its place", d.lit() == "Film C: Cancel", d.lit())


def season_stop(d):
    d.highlight(f"{SEASON}: Stop")
    job = d.seasons[0]
    for n in (2, 3):
        job["current"] = f"S01E0{n + 2}: finding sources"
        job["failed"] = job["failed"] + [{"episode": f"S01E0{n}", "error": "No sources found."}]
        d.refresh()
    errors = d.page.locator(".dl-season .dl-error").all_text_contents()
    check("season: lists its failed episodes",
          errors == ["S01E02: No sources found.", "S01E03: No sources found."], errors)
    check("season: same card, Stop still highlighted",
          d.same_card(SEASON) and d.lit() == f"{SEASON}: Stop", d.lit())
    sent = d.enter()
    check("season: Enter stops that season only", sent == ["/downloads/season/1"], sent)
    check("season: Stop turns into Dismiss, switched on",
          d.wait("""() => { const b = document.querySelector(".dl-season .dl-cancel");
                            return b && b.textContent === "Dismiss" && !b.disabled; }"""))
    check("season: still highlighted", d.lit() == f"{SEASON}: Dismiss", d.lit())
    sent = d.enter()
    check("season: Enter dismisses it", sent == ["/downloads/season/1"], sent)
    check("season: its card goes", d.gone(SEASON), d.names())
    sent = d.enter()
    check("season: Enter then does nothing", sent == [], sent)


def finished_while_highlighted(d):
    d.highlight("Film A: Cancel")
    d.films.remove(d.film("Film A"))
    d.refresh()
    sent = d.enter()
    check("finished: Enter does nothing", sent == [] and d.lit() == "", (sent, d.lit()))
    d.films.insert(0, film(5, "Film New"))
    d.refresh(2)
    sent = d.enter()
    check("finished: a new card doesn't take the highlight", sent == [] and d.lit() == "",
          (sent, d.lit()))
    d.page.keyboard.press("ArrowUp")
    check("finished: Up goes to the card above", d.lit() == f"{SEASON}: Stop", d.lit())
    # Leaving with nothing highlighted: the next page starts as usual.
    d.highlight("Film B: Cancel")
    d.films.remove(d.film("Film B"))
    d.refresh()
    check("finished: nothing highlighted again", d.lit() == "", d.lit())
    d.page.evaluate("() => navHome()")
    d.page.wait_for_selector("#app .cat-tabs")
    check("finished: Home has its highlight", d.wait(f"() => ({LIT})() === 'All'"), d.lit())


def active_to_failed(d):
    d.films.append(film(4, "Film Old", status="failed", error="Disk full"))
    d.refresh()
    d.highlight("Film B: Cancel")
    d.film("Film B").update(status="failed", error="HTTP 500")
    d.refresh(2)
    check("failed: same card, now under Failed", d.same_card("Film B") and d.page.evaluate(
        "() => window.__cards['Film B'].closest('.dl-list').previousElementSibling.className")
        == "dl-failed-header", d.names())
    look = d.page.locator(".dl-item-failed", has_text="Film B")
    text = look.inner_text() if look.count() else ""
    check("failed: shows why, without a bar", "HTTP 500" in text and "Failed" in text
          and not look.locator(".dl-progress-track").is_visible(), text)
    check("failed: its button still highlighted", d.lit() == "Film B: Remove", d.lit())
    sent = d.enter()
    check("failed: Enter removes that one only", sent == ["/downloads/2"], sent)


def clear_all(d):
    d.films += [film(4, "Film Old", status="failed", error="Disk full"),
                film(5, "Film Older", status="failed")]
    d.refresh()
    d.highlight("Clear all")
    d.refresh(2)
    check("Clear all: one button, still highlighted",
          d.lit() == "Clear all" and d.page.locator(".dl-clear-all").count() == 1, d.lit())
    d.enter()
    check("Clear all: the failed ones go", d.gone("Film Older") and d.gone("Film Old"), d.names())
    check("Clear all: removed only those", d.deletes == ["/downloads/4", "/downloads/5"], d.deletes)
    sent = d.enter()
    check("Clear all: Enter then does nothing", sent == [] and d.lit() == "", (sent, d.lit()))
    d.films.append(film(6, "Film Late", status="failed"))
    d.refresh()
    check("Clear all: back, and switched on",
          d.page.locator(".dl-clear-all").count() == 1 and d.page.is_enabled(".dl-clear-all"))


def slow_answers(d):
    button = ".dl-item:has-text('Film B') .dl-cancel"
    # A Cancel without an answer yet, while the page refreshes.
    d.highlight("Film B: Cancel")
    d.hold = "DELETE"
    still = list(d.films)
    d.page.keyboard.press("Enter")
    d.wait_held()
    d.films = still  # the backend hasn't got to it
    d.refresh(2)
    check("slow Cancel: the button stays off", d.page.is_disabled(button))
    d.enter()
    check("slow Cancel: asked once", d.deletes == ["/downloads/2"], d.deletes)
    d.remove("/downloads/2")
    d.release()
    check("slow Cancel: the card goes once it's answered", d.gone("Film B"), d.names())

    # An older answer after a newer one. Beat must not go back.
    d.hold = "GET"
    d.page.clock.run_for(3000)
    d.wait_held()
    d.refresh()
    d.release()
    check("late answer: the newer one stays",
          d.page.inner_text(".dl-item:has-text('Beat') .dl-pct").startswith(
              f"{round(d.beat['progress'] * 100)}%"))

    # One asked before a Cancel must not bring the card back.
    d.highlight("Film C: Cancel")
    d.hold = "GET"
    d.page.clock.run_for(3000)
    d.wait_held()
    d.enter()
    check("late answer: Cancel took the card away", d.gone("Film C"), d.names())
    d.release()
    check("late answer: a cancelled film stays away", "Film C" not in d.names(), d.names())

    # One asked before a Stop still says "running": Stop must not be offered
    # again, since a second one would dismiss the card.
    d.highlight(f"{SEASON}: Stop")
    d.hold = "GET"
    d.page.clock.run_for(3000)
    d.wait_held()
    d.hold = "GET"
    d.page.keyboard.press("Enter")
    d.wait_held(2)
    d.release()
    stop = d.page.locator(".dl-season .dl-cancel:enabled", has_text="Stop").count()
    check("late answer: a stopped season isn't offered Stop again", stop == 0)
    d.release()
    check("late answer: Dismiss once the page knows",
          d.wait(f"() => ({LIT})() === '{SEASON}: Dismiss'"), d.lit())


def scrolled_away(d):
    d.films += [film(i, f"Film {i}", status="failed", error="Disk full") for i in range(10, 25)]
    d.refresh()
    d.page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
    where = "() => Math.round(window.__last.getBoundingClientRect().top)"
    d.page.evaluate("() => { window.__last = [...document.querySelectorAll('.dl-item')].pop(); }")
    before = d.page.evaluate(where)
    d.films.remove(d.film("Film C"))
    d.films.append(film(30, "Film Newest", status="failed"))
    d.refresh(2)
    # Chrome keeps the page in place itself when something above changes, but
    # only when it draws: a screenshot makes it.
    d.page.screenshot()
    after = d.page.evaluate(where)
    y = d.page.evaluate("() => window.scrollY")
    check("scrolled away: what you look at stays put", abs(after - before) <= 2 and y > 0,
          (before, after, y))
    check("scrolled away: the highlight is where it was", d.lit() == f"{SEASON}: Stop", d.lit())


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for case in (film_cancel, season_stop, finished_while_highlighted, active_to_failed,
                     clear_all, slow_answers, scrolled_away):
            d = Downloads(browser, **({"width": 1000, "height": 600} if case is scrolled_away else {}))
            try:
                case(d.open())
            except AssertionError as e:  # the other cases still say something
                check(f"{case.__name__}: ran to the end", False, e)
            d.page.close()
        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
