"""Shared fake backend for the source-list browser tests (smoke_picker_keys,
smoke_source_cache, smoke_play_feedback, smoke_one_click).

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
"""
import json
import os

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
        wait (up to 5 s) until one is held: the browser may not have sent it
        yet, and route handlers only run while Playwright is waiting."""
        if page is not None:
            for _ in range(100):
                if any(kind is None or k == kind for k, _r, _p in self.held):
                    break
                page.wait_for_timeout(50)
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
    page.goto(FRONTEND)
    page.wait_for_selector("#power")
    # #power is in index.html; main.js (the last file) may not have run yet (a loaded PC).
    page.wait_for_function("typeof boot === 'function'")
    return page


def open_detail(page, tmdb_id, typ):
    page.evaluate(f"() => navPush('detail', {{ id: {tmdb_id}, type: '{typ}' }})")
    page.wait_for_selector(".detail")
    if typ == "tv":
        page.wait_for_selector(".ep-card")
    # Let the 400 ms prefetch debounce pass.
    page.wait_for_timeout(600)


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
