"""Shared by the browser tests: waiting (wait_until, settle, freeze) for all of
them, and the fake backend of the source-list ones (smoke_picker_keys,
smoke_source_cache, smoke_play_feedback, smoke_one_click, ...).

Not a test itself (run_all.py runs smoke_*.py only). It answers every call
to http://127.0.0.1:8790 in the browser with page.route and stubs the Tauri
bridge, so no backend, DB or keys are needed. Shapes follow the real API:
POST /sources/{id} -> {sources, count, key, from_cache, age_s},
POST /sources/resolve -> {download_url, error, ...}, GET /settings -> dict.

Titles: movie 100 "Movie X", movie 79744 "Susanna", tv 79744 "The Rookie"
(one season of 3 episodes). Each source's hash names its key, e.g.
"tv-79744-1-2-h0", so a test can tell which title's sources it sees.

Slow calls: put a kind ("sources", "resolve", "play") in `hold`; those
requests are kept unanswered until release(kind) answers them, so a test
can act while one is in flight without blocking Playwright's thread.

Waiting: wait for the thing itself, not for a time. A fixed wait is too short
on a loaded PC and too long everywhere else.
- something on the page: page.wait_for_selector / wait_for_function;
- something the fake backend recorded: wait_until;
- something that must NOT happen: settle, so that it would have happened by
  now if it was going to;
- the app's own timers (polls, debounces, holds): page.clock.install()
  before page.goto, then page.clock.run_for(ms). Call freeze(page) first when
  "not before N ms" matters: until then the page's clock also runs by itself.
"""
import json
import os
import time

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")

TAURI_STUB = """
window.__TAURI_INTERNALS__ = {
  invoke: (cmd) => Promise.resolve(cmd === "app_get_version" ? "0.0.0" : null),
};
window.__dialogs = [];
window.alert = (m) => { window.__dialogs.push(String(m)); };
"""

TITLES = {
    ("movie", 100): {"id": 100, "_type": "movie", "media_type": "movie", "title": "Movie X",
                     "release_date": "2020-01-01", "genres": [], "overview": ""},
    ("movie", 79744): {"id": 79744, "_type": "movie", "media_type": "movie",
                       "title": "Susanna", "release_date": "1957-01-01", "genres": [],
                       "overview": ""},
    ("tv", 79744): {"id": 79744, "_type": "tv", "media_type": "tv", "name": "The Rookie",
                    "first_air_date": "2018-10-16", "genres": [], "overview": "",
                    "seasons": [{"season_number": 1, "episode_count": 3}],
                    "last_episode_to_air": {"season_number": 1, "episode_number": 3}},
}


def wait_until(page, fn, timeout_s=15.0):
    """Wait until fn() is true and return what it last gave. For what only
    this side can see (requests the fake recorded). It doesn't raise: the check
    that follows says what's missing."""
    end = time.monotonic() + timeout_s
    while True:
        got = fn()
        if got or time.monotonic() > end:
            return got
        page.wait_for_timeout(10)  # route handlers only run while Playwright waits


SETTLE_URL = "http://settle.invalid/"


def settle(page, rounds=6):
    """Let the page finish what it's doing before checking that something did
    NOT happen. It sends a request of its own and waits for the answer, a few
    times over. Requests are answered in order, so each round is long enough
    for the page to get one answer and send what follows from it, however slow
    the PC is. Requests a test holds back don't matter. Timers aren't waited
    for: use page.clock for those."""
    if not getattr(page, "_settle_route", False):
        page.route(SETTLE_URL, lambda r: r.fulfill(json={}))
        page._settle_route = True
    # A JSON POST, like the app's own: those take the longest way round
    # (the browser asks for permission first).
    page.evaluate("""async ([url, rounds]) => {
      for (let i = 0; i < rounds; i++) {
        const r = await fetch(url, { method: "POST", body: "{}",
                                     headers: { "Content-Type": "application/json" } });
        await r.json();
      }
    }""", [SETTLE_URL, rounds])


def freeze(page):
    """Stop the page's clock (page.clock.install() came before page.goto):
    from here its timers only run in page.clock.run_for(ms)."""
    # Playwright can only stop it at a time still to come, so it jumps ahead a
    # little; a timer due in between runs once.
    page.clock.pause_at(page.evaluate("Date.now()") / 1000 + 5)


def wait_for_home(page):
    """Wait until the app has started and drawn Home. A test that opens another
    page before that can find Home drawn over it."""
    page.wait_for_selector("#app .cat-tabs")


class FakeBackend:
    def __init__(self, settings=None, n_sources=3):
        self.calls = []          # (method, path, body or None)
        self.settings = dict(settings or {})
        self.n_sources = n_sources
        self.fail_hashes = {}    # hash -> error text from /sources/resolve
        self.hold = set()        # kinds to keep unanswered until release()
        self.held = []           # (kind, route, payload)
        self.key_override = None  # fn(key dict) -> key dict echoed instead
        self.sources_override = None  # fn(key dict) -> list of sources

    # -- helpers for tests -------------------------------------------------
    def posts(self, prefix):
        return [c for c in self.calls if c[0] == "POST" and c[1].startswith(prefix)]

    def source_calls(self):
        return [c for c in self.posts("/sources/") if c[1] != "/sources/resolve"]

    def resolved_hashes(self):
        return [c[2].get("hash") for c in self.posts("/sources/resolve")]

    def release(self, kind=None, page=None):
        """Answer held requests (of one kind, or all). With *page*, first
        wait until one is held: the browser may not have sent it yet."""
        if page is not None:
            wait_until(page, lambda: any(kind is None or k == kind for k, _r, _p in self.held))
        keep = []
        for k, r, payload in self.held:
            if kind is None or k == kind:
                try:
                    r.fulfill(json=payload)
                except Exception:
                    pass  # the page aborted it
            else:
                keep.append((k, r, payload))
        self.held = keep

    @staticmethod
    def sources_for(key, n):
        tag = f"{key['type']}-{key['tmdb_id']}-{key['season']}-{key['episode']}"
        return [{"hash": f"{tag}-h{i}", "title": f"{tag} source {i}", "quality": "1080p",
                 "size": 2.0 + i, "seeders": 100 - i, "provider": tag, "tags": [],
                 "cached": i == 0} for i in range(n)]

    # -- routing -----------------------------------------------------------
    def _answer(self, kind, r, payload):
        if kind in self.hold:
            self.held.append((kind, r, payload))
            return
        r.fulfill(json=payload)

    def route(self, r):
        full = r.request.url.split("8790", 1)[1]
        path = full.split("?")[0]
        query = full.split("?", 1)[1] if "?" in full else ""
        method = r.request.method
        body = None
        if method in ("POST", "PUT"):
            try:
                body = json.loads(r.request.post_data or "{}")
            except Exception:
                body = None
        self.calls.append((method, path, body))
        parts = path.strip("/").split("/")

        if path == "/settings":
            return r.fulfill(json=self.settings)
        if path == "/sources/resolve":
            h = (body or {}).get("hash")
            if h in self.fail_hashes:
                payload = {"download_url": None, "error": self.fail_hashes[h]}
            else:
                payload = {"download_url": f"http://cdn.invalid/{h}.mkv", "file_id": 1,
                           "files": [{"file_id": 1, "name": f"{h}.mkv", "size": 1}]}
            return self._answer("resolve", r, payload)
        if parts[0] == "sources" and len(parts) == 2 and method == "POST":
            b = body or {}
            typ = b.get("media_type") or "movie"
            key = {"tmdb_id": int(parts[1]), "type": typ,
                   "season": b.get("season") if typ == "tv" else None,
                   "episode": b.get("episode") if typ == "tv" else None}
            srcs = (self.sources_override(key) if self.sources_override
                    else self.sources_for(key, self.n_sources))
            echo = self.key_override(key) if self.key_override else key
            return self._answer("sources", r, {"sources": srcs, "count": len(srcs), "key": echo,
                                               "from_cache": False, "age_s": 0})
        if path == "/play" and method == "POST":
            return self._answer("play", r, {"ok": True})
        if path == "/play/position":
            return r.fulfill(json={"playing": True, "ended": False, "error": None,
                                   "time_pos": 1.0, "duration": 2700.0, "pause": False})
        if path == "/play/quit":
            return r.fulfill(json={"stopped": True})
        if parts[:2] == ["tmdb", "title"]:
            typ = "tv" if "type=tv" in query else "movie"
            t = TITLES.get((typ, int(parts[2])))
            return r.fulfill(json=t) if t else r.fulfill(status=404, json={})
        if parts[:2] == ["tmdb", "season"]:
            eps = [{"episode_number": n, "name": f"Episode {n}", "overview": ""}
                   for n in (1, 2, 3)]
            return r.fulfill(json={"episodes": eps})
        if path == "/downloads":
            return r.fulfill(json={"downloads": []})
        if path in ("/tmdb/popular", "/tmdb/latest"):
            return r.fulfill(json={"movie": [], "tv": []})
        if path in ("/watch/continue", "/library", "/watch"):
            return r.fulfill(json={"items": []})
        return r.fulfill(json={})

    def install(self, page):
        page.add_init_script(TAURI_STUB)
        page.route("http://127.0.0.1:8790/**", self.route)


def open_page(browser, backend):
    page = browser.new_page()
    backend.install(page)
    page.clock.install()  # for the prefetch's debounce, in open_detail
    page.goto(FRONTEND)
    wait_for_home(page)
    return page


def open_detail(page, tmdb_id, typ):
    page.evaluate(f"() => navPush('detail', {{ id: {tmdb_id}, type: '{typ}' }})")
    page.wait_for_selector(".detail")
    if typ == "tv":
        page.wait_for_selector(".ep-card")
    # Let the source prefetch happen (400 ms after the page opens) and answer.
    page.clock.run_for(400)
    settle(page)


class Checks:
    def __init__(self):
        self.results = []

    def __call__(self, name, ok, detail=""):
        self.results.append((name, bool(ok), detail))
        print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))

    def finish(self):
        import sys
        failed = [r for r in self.results if not r[1]]
        print(f"\n{len(self.results) - len(failed)}/{len(self.results)} passed")
        sys.exit(1 if failed else 0)
