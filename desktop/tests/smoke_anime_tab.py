"""Headless browser test of the Anime tab (v0.4.2).

What it checks:
- Home, Search and Library have the tabs All / Movies / TV / Anime; under
  Anime a second row, All / Shows / Movies.
- Anime is Animation + Japanese (genre_ids has 16, original_language "ja" or
  origin_country "JP"), as the backend's seasons.is_anime: Solo Leveling and
  Your Name are anime; Arcane (American animation) stays under TV.
- Movies and TV leave anime out; All has everything.
- Home's Anime tab has its own rows from GET /tmdb/anime (Continue Watching's
  anime, Airing This Week, Popular, New, Top Rated); its Movies sub-tab hides
  Airing This Week (shows only).
- The tab picked is remembered per screen across a reload.
- Keyboard: the two tab rows are separate focus rows, and Enter on a tab
  keeps focus on that tab after the page redraws.
- Library filters by the backend's `anime` flag.

The TMDB fields are those of the real titles (genre_ids, original_language,
origin_country as TMDB lists them). Fully faked: every backend call is
answered in the browser and the Tauri bridge is a stub.

  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  python desktop/tests/smoke_anime_tab.py

HM_FRONTEND overrides the frontend URL (run_all.py sets it).
"""
import json
import os
import sys

from playwright.sync_api import sync_playwright

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []

TAURI_STUB = """
window.__TAURI_INTERNALS__ = {
  invoke: (cmd) => Promise.resolve(cmd === "app_get_version" ? "0.0.0" : null),
};
"""

SOLO = {"id": 127532, "name": "Solo Leveling", "poster_path": "/sl.jpg",
        "genre_ids": [16, 10759, 10765], "original_language": "ja", "origin_country": ["JP"]}
FRIEREN = {"id": 209867, "name": "Frieren: Beyond Journey's End", "poster_path": "/fr.jpg",
           "genre_ids": [16, 10759, 10765], "original_language": "ja", "origin_country": ["JP"]}
ROOKIE = {"id": 79744, "name": "The Rookie", "poster_path": "/ro.jpg",
          "genre_ids": [80, 18, 35], "original_language": "en", "origin_country": ["US"]}
ARCANE = {"id": 94605, "name": "Arcane", "poster_path": "/ar.jpg",
          "genre_ids": [16, 10765, 10759], "original_language": "en", "origin_country": ["US"]}
YOUR_NAME = {"id": 372058, "title": "Your Name.", "poster_path": "/yn.jpg",
             "genre_ids": [16, 10749, 18], "original_language": "ja"}
DUNE2 = {"id": 693134, "title": "Dune: Part Two", "poster_path": "/du.jpg",
         "genre_ids": [878, 12], "original_language": "en"}

POPULAR = {"movie": [YOUR_NAME, DUNE2], "tv": [SOLO, ROOKIE, ARCANE]}
# Shaped like GET /tmdb/anime (backend TmdbClient.anime).
ANIME = {
    "airing": [SOLO, FRIEREN],
    "popular": {"tv": [SOLO, FRIEREN], "movie": [YOUR_NAME]},
    "new": {"tv": [FRIEREN], "movie": []},
    "top": {"tv": [FRIEREN], "movie": [YOUR_NAME]},
}
# Shaped like GET /watch (backend continue_watching), with its anime flag.
WATCH = {"items": [
    {"title_id": 127532, "title": "Solo Leveling", "type": "tv", "anime": True,
     "poster": "/tmdb/poster/127532", "season": 1, "episode": 3, "position_ms": 0,
     "duration_ms": None, "completed": False},
    {"title_id": 79744, "title": "The Rookie", "type": "tv", "anime": False,
     "poster": "/tmdb/poster/79744", "season": 2, "episode": 1, "position_ms": 0,
     "duration_ms": None, "completed": False},
]}
# Shaped like GET /library (backend build_library), with its anime flag.
LIBRARY = {"titles": [
    {"tmdb_id": 127532, "type": "tv", "title": "Solo Leveling", "anime": True,
     "poster": "/x", "file_count": 1, "episodes": []},
    {"tmdb_id": 372058, "type": "movie", "title": "Your Name.", "anime": True,
     "poster": "/x", "file_count": 1, "episodes": []},
    {"tmdb_id": 94605, "type": "tv", "title": "Arcane", "anime": False,
     "poster": "/x", "file_count": 1, "episodes": []},
]}


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


class Fake:
    def __init__(self):
        self.calls = []

    def route(self, r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        self.calls.append((r.request.method, path))
        if path == "/watch/status":
            return r.fulfill(json={"status": {}})
        if path == "/watch":
            return r.fulfill(json=WATCH)
        if path == "/tmdb/popular":
            return r.fulfill(json=POPULAR)
        if path == "/tmdb/anime":
            return r.fulfill(json=ANIME)
        if path == "/tmdb/latest":
            return r.fulfill(json={"movie": [], "tv": []})
        if path == "/tmdb/home":
            return r.fulfill(json={"results": []})
        if path == "/tmdb/recommendations":
            return r.fulfill(json={"for_you": [], "because": None})
        if path == "/tmdb/search":
            return r.fulfill(json={"movie": [YOUR_NAME, DUNE2], "tv": [SOLO, ARCANE]})
        if path == "/library":
            return r.fulfill(json=LIBRARY)
        if path == "/sync/startup":
            return r.fulfill(json={"done": True, "changed": 0})
        return r.fulfill(json={})

    def count(self, path):
        return sum(1 for _, p in self.calls if p == path)


def tabs(page):
    """[(level, label, active)] of the tab rows on the page."""
    return page.evaluate("""() => [...document.querySelectorAll('#app .cat-tab')]
        .map(t => [t.dataset.level, t.textContent, t.classList.contains('active')])""")


def active(page):
    return [label for _, label, on in tabs(page) if on]


def rows(page):
    """{row title: ["type:id", ...]} for Home's rows."""
    return page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#app .row')]
        .map(r => [r.querySelector('h2').textContent,
                   [...r.querySelectorAll('.card')].map(c => {
                       const it = c._item || c._statusItem;
                       return it ? it.type + ':' + it.id : '?';
                   })]))""")


def grid(page):
    return page.evaluate("""() => [...document.querySelectorAll('#app .grid .card')]
        .map(c => { const it = c._item || c._statusItem; return it.type + ':' + it.id; })""")


def click_tab(page, level, label):
    page.click(f"#app .cat-tab[data-level='{level}']:text-is('{label}')")
    page.wait_for_timeout(150)


def open_page(page):
    page.goto(FRONTEND)
    page.wait_for_selector("#power")
    page.wait_for_function("typeof navPush === 'function'")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        fake = Fake()
        context = browser.new_context()
        page = context.new_page()
        page.add_init_script(TAURI_STUB)
        page.route("http://127.0.0.1:8790/**", fake.route)
        page.route("https://image.tmdb.org/**", lambda r: r.abort())
        open_page(page)
        page.wait_for_selector("#app .row .card", timeout=5000)

        # ---- Home
        check("Home tabs", [(lv, lb) for lv, lb, _ in tabs(page)]
              == [("main", "All"), ("main", "Movies"), ("main", "TV"), ("main", "Anime")],
              tabs(page))
        check("opens on All", active(page) == ["All"], active(page))
        r = rows(page)
        check("All: everything", r.get("Popular") == ["movie:372058", "movie:693134", "tv:127532",
                                                      "tv:79744", "tv:94605"], r.get("Popular"))
        click_tab(page, "main", "TV")
        r = rows(page)
        check("TV: no anime, Arcane stays", r.get("Popular") == ["tv:79744", "tv:94605"],
              r.get("Popular"))
        check("TV: Continue Watching without the anime",
              r.get("Continue Watching") == ["tv:79744"], r.get("Continue Watching"))
        click_tab(page, "main", "Movies")
        r = rows(page)
        check("Movies: no anime movies", r.get("Popular") == ["movie:693134"], r.get("Popular"))
        check("no /tmdb/anime yet", fake.count("/tmdb/anime") == 0)

        click_tab(page, "main", "Anime")
        page.wait_for_selector("#app .row h2:text-is('Popular Anime')", timeout=5000)
        check("Anime: second tab row", [(lv, lb) for lv, lb, _ in tabs(page) if lv == "sub"]
              == [("sub", "All"), ("sub", "Shows"), ("sub", "Movies")], tabs(page))
        check("Anime and its All active", active(page) == ["Anime", "All"], active(page))
        r = rows(page)
        check("Anime rows", list(r) == ["Continue Watching", "Airing This Week", "Popular Anime",
                                        "New Anime", "Top Rated Anime"], list(r))
        check("Anime CW: only the anime", r.get("Continue Watching") == ["tv:127532"],
              r.get("Continue Watching"))
        check("Popular Anime: shows and movies",
              r.get("Popular Anime") == ["tv:127532", "tv:209867", "movie:372058"],
              r.get("Popular Anime"))
        check("one /tmdb/anime", fake.count("/tmdb/anime") == 1, fake.count("/tmdb/anime"))

        click_tab(page, "sub", "Shows")
        r = rows(page)
        check("Shows: no movies", r.get("Popular Anime") == ["tv:127532", "tv:209867"]
              and "Top Rated Anime" in r and r["Top Rated Anime"] == ["tv:209867"], r)
        click_tab(page, "sub", "Movies")
        r = rows(page)
        check("Movies: no Airing, no shows", list(r) == ["Popular Anime", "Top Rated Anime"]
              and r["Popular Anime"] == ["movie:372058"], r)
        check("still one /tmdb/anime", fake.count("/tmdb/anime") == 1)

        # Remembered across a reload.
        open_page(page)
        page.wait_for_selector("#app .row h2:text-is('Popular Anime')", timeout=5000)
        check("reload: Home opens on Anime > Movies", active(page) == ["Anime", "Movies"],
              active(page))
        check("reload: same rows", list(rows(page)) == ["Popular Anime", "Top Rated Anime"],
              list(rows(page)))

        # Keyboard: each tab row is a focus row; Enter keeps focus on its tab.
        page.wait_for_timeout(200)
        fr = page.evaluate("() => focusRows.slice(0, 2).map(r => r.map(e => e.textContent))")
        check("two tab focus rows", fr == [["All", "Movies", "TV", "Anime"],
                                           ["All", "Shows", "Movies"]], fr)
        page.evaluate("() => setFocus(0, 2)")  # TV
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        foc = page.evaluate("() => { const f = currentFocus(); "
                            "return f ? [f.dataset.level, f.textContent, f.classList.contains('active')] : null; }")
        check("Enter on TV: TV active and still focused", foc == ["main", "TV", True], foc)
        check("TV has no second row", not [t for t in tabs(page) if t[0] == "sub"])
        page.evaluate("() => setFocus(0, 3)")  # Anime
        page.keyboard.press("Enter")
        page.wait_for_selector("#app .cat-subtabs", timeout=5000)
        page.wait_for_timeout(200)
        page.keyboard.press("ArrowDown")
        page.wait_for_timeout(100)
        foc = page.evaluate("() => { const f = currentFocus(); return f ? [f.dataset.level, f.textContent] : null; }")
        check("Down from the tabs reaches the second row", foc and foc[0] == "sub", foc)

        # ---- Search (its own remembered tab: none yet, so All)
        page.evaluate("() => navPush('search', { query: 'solo' })")
        page.wait_for_selector("#app .grid .card", timeout=5000)
        check("Search opens on All", active(page) == ["All"], active(page))
        check("Search All", grid(page) == ["movie:372058", "movie:693134", "tv:127532", "tv:94605"],
              grid(page))
        click_tab(page, "main", "TV")
        check("Search TV: Arcane only", grid(page) == ["tv:94605"], grid(page))
        click_tab(page, "main", "Anime")
        check("Search Anime", grid(page) == ["movie:372058", "tv:127532"], grid(page))
        click_tab(page, "sub", "Shows")
        check("Search Anime > Shows", grid(page) == ["tv:127532"], grid(page))
        page.evaluate("() => navPush('search', { query: 'solo leveling' })")
        page.wait_for_selector("#app .grid .card", timeout=5000)
        check("a new search opens on the last tab", active(page) == ["Anime", "Shows"],
              active(page))

        # ---- Library
        page.evaluate("() => navPush('library', {})")
        page.wait_for_selector("#app .cat-tabs", timeout=5000)
        page.wait_for_selector("#app .grid .card", timeout=5000)
        check("Library has the tabs, on All", active(page) == ["All"], active(page))
        check("Library All", grid(page) == ["tv:127532", "movie:372058", "tv:94605"], grid(page))
        click_tab(page, "main", "TV")
        check("Library TV: Arcane", grid(page) == ["tv:94605"], grid(page))
        click_tab(page, "main", "Anime")
        check("Library Anime", grid(page) == ["tv:127532", "movie:372058"], grid(page))
        click_tab(page, "sub", "Movies")
        check("Library Anime > Movies", grid(page) == ["movie:372058"], grid(page))
        check("Library count follows the tab",
              page.inner_text("#app .row h2") == "My Library (1)", page.inner_text("#app .row h2"))
        click_tab(page, "main", "Movies")
        check("Library Movies: nothing, says so",
              grid(page) == [] and "Nothing downloaded" in page.inner_text("#app"),
              grid(page))

        saved = page.evaluate("() => ['home', 'search', 'library'].map(s => localStorage.getItem('hm.tabs.' + s))")
        # Home went Anime > Movies, TV, Anime again: the Anime sub-tab is kept.
        check("each screen remembers its own tab",
              [json.loads(v) for v in saved] == [{"cat": "anime", "sub": "movie"},
                                                 {"cat": "anime", "sub": "tv"},
                                                 {"cat": "movie", "sub": "movie"}], saved)
        browser.close()

    failed = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
