"""Headless browser test of watch status on every card (v0.3.1).

What it checks:
- Home rows other than Continue Watching get a progress bar (movie position,
  show watched / aired) and a checkmark when done, from one POST
  /watch/status per batch, with typed ids (tv 79744 and movie 79744 apart).
- Titles with nothing watched get no bar.
- After progress changes (progressChanged), the cards are asked again and
  updated in place.
- Search results are decorated too.
- Library cards are decorated too (v0.4.0), and the library title page shows
  a bar per episode from its own position.

Fully faked: every backend call is answered in the browser and the Tauri
bridge is a stub, so no backend, DB or keys are needed.

  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  python desktop/tests/smoke_card_status.py

HM_FRONTEND overrides the frontend URL (run_all.py sets it).
"""
import json
import os
import sys

from playwright.sync_api import sync_playwright

from hm_fakes import settle

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []

TAURI_STUB = """
window.__TAURI_INTERNALS__ = {
  invoke: (cmd) => Promise.resolve(cmd === "app_get_version" ? "0.0.0" : null),
};
"""

POPULAR = {
    "movie": [{"id": 79744, "title": "Susanna", "poster_path": "/a.jpg"},
              {"id": 7, "title": "Unwatched Film", "poster_path": "/b.jpg"}],
    "tv": [{"id": 79744, "name": "The Rookie", "poster_path": "/c.jpg"},
           {"id": 8, "name": "Done Show", "poster_path": "/d.jpg"}],
}


# Shaped like GET /library (backend/app/library.py).
LIBRARY = [
    {"tmdb_id": 79744, "type": "tv", "title": "The Rookie", "poster_path": "/c.jpg",
     "file_count": 2, "episodes": [
         {"season": 1, "episode": 1, "completed": True, "position_ms": 0, "duration_ms": 0},
         {"season": 1, "episode": 2, "completed": False, "position_ms": 600000,
          "duration_ms": 2400000},
         {"season": 1, "episode": 3, "completed": False, "position_ms": 0, "duration_ms": 0}]},
    {"tmdb_id": 7, "type": "movie", "title": "Unwatched Film", "poster_path": "/b.jpg",
     "file_count": 1, "episodes": [
         {"season": None, "episode": None, "completed": False, "position_ms": 0,
          "duration_ms": 0}]},
]


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


class Fake:
    def __init__(self):
        self.calls = []
        self.status = {
            "movie:79744": {"frac": 0.25, "done": False},
            "tv:79744": {"frac": 0.5, "done": False, "watched": 5, "aired": 10},
            "tv:8": {"frac": 1.0, "done": True, "watched": 12, "aired": 12},
        }

    def route(self, r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        method = r.request.method
        body = None
        if method == "POST":
            try:
                body = json.loads(r.request.post_data or "{}")
            except Exception:
                body = None
        self.calls.append((method, path, body))
        if path == "/watch/status":
            keys = [f"{t['type']}:{t['id']}" for t in (body or {}).get("titles", [])]
            return r.fulfill(json={"status": {k: self.status.get(k) for k in keys}})
        if path == "/watch":
            return r.fulfill(json={"items": []})
        if path == "/tmdb/popular":
            return r.fulfill(json=POPULAR)
        if path == "/tmdb/latest":
            return r.fulfill(json={"movie": [], "tv": []})
        if path == "/tmdb/home":
            return r.fulfill(json={"results": []})
        if path == "/tmdb/recommendations":
            return r.fulfill(json={"for_you": {}, "because": {}})
        if path == "/tmdb/search":
            return r.fulfill(json={"movie": [POPULAR["movie"][0]], "tv": [POPULAR["tv"][1]]})
        if path == "/library":
            return r.fulfill(json={"titles": LIBRARY})
        if path == "/sync/startup":
            return r.fulfill(json={"done": True, "changed": 0})
        return r.fulfill(json={})

    def status_posts(self):
        return [c[2] for c in self.calls if c[0] == "POST" and c[1] == "/watch/status"]


def card_state(page):
    return page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#app .card')]
        .filter(c => c._item || c._statusItem).map(c => {
            const it = c._item || c._statusItem;
            const fill = c.querySelector('.card-progress > i');
            return [it.type + ':' + it.id, {
                bar: fill ? fill.style.width : null,
                check: !!c.querySelector('.card-check'),
            }];
        }))""")


def let_decorate(page):
    """Let the page ask about its cards again if it's going to: it does 30 ms
    after a change, and drawing the bars is a change too."""
    page.clock.run_for(100)
    settle(page)


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        fake = Fake()
        page = browser.new_page()
        page.add_init_script(TAURI_STUB)
        page.route("http://127.0.0.1:8790/**", fake.route)
        page.route("https://image.tmdb.org/**", lambda r: r.abort())
        page.clock.install()
        page.goto(FRONTEND)
        page.wait_for_selector("#app .row .card-progress")
        let_decorate(page)

        st = card_state(page)
        check("movie in progress: quarter bar, no check",
              st.get("movie:79744") == {"bar": "25%", "check": False}, st.get("movie:79744"))
        check("show half watched: half bar",
              st.get("tv:79744") == {"bar": "50%", "check": False}, st.get("tv:79744"))
        check("caught-up show: full bar and check",
              st.get("tv:8") == {"bar": "100%", "check": True}, st.get("tv:8"))
        check("nothing watched: no bar",
              st.get("movie:7") == {"bar": None, "check": False}, st.get("movie:7"))
        posts = fake.status_posts()
        check("one status request for the row", len(posts) == 1, len(posts))
        asked = sorted(f"{t['type']}:{t['id']}" for t in (posts[0]["titles"] if posts else []))
        check("typed ids, each once",
              asked == ["movie:7", "movie:79744", "tv:79744", "tv:8"], asked)
        tip = page.evaluate("""() => [...document.querySelectorAll('#app .card')]
            .find(c => c._item && c._item.type === 'tv' && c._item.id === 79744)
            .querySelector('.poster-wrap').title""")
        check("show bar says how many episodes", tip == "5 of 10 episodes watched", tip)

        # Progress changes (a play ended, marked watched): asked again.
        fake.status["movie:79744"] = {"frac": 1.0, "done": True}
        fake.status["tv:8"] = {"frac": 12 / 13, "done": False, "watched": 12, "aired": 13}
        page.evaluate("progressChanged()")
        page.wait_for_function(
            """() => [...document.querySelectorAll('#app .card')].some(c => c._item
                && c._item.type === 'movie' && c._item.id === 79744 && c.querySelector('.card-check'))""")
        let_decorate(page)
        st = card_state(page)
        check("finished movie gets its check in place",
              st.get("movie:79744") == {"bar": "100%", "check": True}, st.get("movie:79744"))
        check("a new episode takes the show's check away",
              st.get("tv:8", {}).get("check") is False and st["tv:8"]["bar"] != "100%",
              st.get("tv:8"))
        check("asked again once", len(fake.status_posts()) == 2, len(fake.status_posts()))

        # Search results are cards too.
        page.evaluate("navPush('search', {query: 'x'})")
        page.wait_for_selector("#app .grid .card .card-check")
        let_decorate(page)
        st = card_state(page)
        check("search results decorated",
              st.get("tv:8", {}).get("bar") is not None
              and st.get("movie:79744") == {"bar": "100%", "check": True}, st)
        check("search reused the answers (no new request)",
              len(fake.status_posts()) == 2, len(fake.status_posts()))

        # Library cards.
        page.evaluate("navPush('library', {})")
        page.wait_for_selector("#app .grid .card .card-progress")
        let_decorate(page)
        st = card_state(page)
        check("library show card has its bar",
              st.get("tv:79744") == {"bar": "50%", "check": False}, st.get("tv:79744"))
        check("library card with nothing watched has none",
              st.get("movie:7") == {"bar": None, "check": False}, st.get("movie:7"))
        check("library trash button still there",
              page.locator("#app .grid .card .lib-trash").count() == 2)

        # Library title page: a bar per episode with progress.
        page.evaluate("navPush('librarytitle', {id: 79744, type: 'tv'})")
        page.wait_for_selector("#app .ep-row")
        bars = page.evaluate("""() => [...document.querySelectorAll('#app .ep-row')]
            .map(r => { const i = r.querySelector('.lib-ep-progress > i');
                        return i ? i.style.width : null; })""")
        check("episode bars: done, quarter, none", bars == ["100%", "25%", None], bars)
        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
