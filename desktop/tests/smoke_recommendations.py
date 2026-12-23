"""Headless browser test of Home's recommendation rows (v0.4.3).

What it checks:
- Home's last two rows are "Recommended for You", then "Because You Watched
  <title>" (named after the title it's based on), from GET
  /tmdb/recommendations; Trakt's recommendations are no longer asked for.
- The rows follow the category tabs like every other row: anime picks only
  under Anime (where the two rows are last too), Movies / TV leave anime
  out, and a row left empty by a tab isn't drawn.
- No Trakt dot in the top bar, even when Trakt isn't signed in: Trakt is
  only the optional history import now.
- "Because You Watched" follows the tab: each tab draws its own row (the
  title last watched in that tab), and a tab with none draws no Because
  row. Only one is ever drawn.
- With `because: {}` (nothing watched yet), only what there is is drawn.

The items are shaped as GET /tmdb/recommendations returns them: TMDB list
results (real titles, with their genre_ids / original_language /
origin_country) plus media_type. Fully faked: every backend call is answered
in the browser and the Tauri bridge is a stub.

  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  python desktop/tests/smoke_recommendations.py

HM_FRONTEND overrides the frontend URL (run_all.py sets it).
"""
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


def tv(tmdb_id, name, genres, lang="en", country="US"):
    return {"id": tmdb_id, "name": name, "poster_path": f"/p{tmdb_id}.jpg", "genre_ids": genres,
            "original_language": lang, "origin_country": [country], "media_type": "tv"}


def movie(tmdb_id, title, genres, lang="en"):
    return {"id": tmdb_id, "title": title, "poster_path": f"/p{tmdb_id}.jpg", "genre_ids": genres,
            "original_language": lang, "media_type": "movie"}


BETTER_CALL_SAUL = tv(60059, "Better Call Saul", [80, 18])
DEMON_SLAYER = tv(85937, "Demon Slayer: Kimetsu no Yaiba", [16, 10759, 10765], "ja", "JP")
WEATHERING = movie(568160, "Weathering with You", [16, 10749, 14], "ja")
DUNE2 = movie(693134, "Dune: Part Two", [878, 12])
ARRIVAL = movie(329865, "Arrival", [18, 878])
NINE_ONE_ONE = tv(75219, "9-1-1", [18, 80])
CHICAGO_PD = tv(58841, "Chicago P.D.", [80, 18])
FRIEREN = tv(209867, "Frieren: Beyond Journey's End", [16, 10759, 10765], "ja", "JP")

ROOKIE = {"id": 79744, "type": "tv", "title": "The Rookie"}
YOUR_NAME = {"id": 372058, "type": "movie", "title": "Your Name."}
INCEPTION = {"id": 27205, "type": "movie", "title": "Inception"}
RECS = {
    # Also one per tab. Movies has a pick All doesn't show; only one anime
    # movie watched, so Anime > Movies has none.
    "for_you": {
        "all": [BETTER_CALL_SAUL, DEMON_SLAYER, WEATHERING, DUNE2],
        "tv": [BETTER_CALL_SAUL],
        "movie": [DUNE2, ARRIVAL],
        "anime": [DEMON_SLAYER, WEATHERING],
        "anime:tv": [DEMON_SLAYER],
    },
    # One row per tab, as the backend builds them: each from the title last
    # watched in that tab, its picks kept to the tab. No anime show watched,
    # so Anime > Shows has none.
    "because": {
        "all": {"seed": ROOKIE, "items": [NINE_ONE_ONE, CHICAGO_PD, FRIEREN]},
        "tv": {"seed": ROOKIE, "items": [NINE_ONE_ONE, CHICAGO_PD]},
        "movie": {"seed": INCEPTION, "items": [DUNE2]},
        "anime": {"seed": YOUR_NAME, "items": [FRIEREN, WEATHERING]},
        "anime:movie": {"seed": YOUR_NAME, "items": [WEATHERING]},
    },
}
POPULAR = {"movie": [movie(27205, "Inception", [28, 878, 12])],
           "tv": [tv(1396, "Breaking Bad", [18, 80])]}
ANIME = {"airing": [FRIEREN], "popular": {"tv": [FRIEREN], "movie": []},
         "new": {"tv": [], "movie": []}, "top": {"tv": [], "movie": []}}


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


class Fake:
    def __init__(self):
        self.calls = []
        self.recs = RECS

    def route(self, r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        self.calls.append(path)
        if path in ("/tmdb/status", "/sources/status"):
            return r.fulfill(json={"configured": True})
        if path == "/drive/status":
            return r.fulfill(json={"connected": True, "needs_reconnect": False})
        if path == "/trakt/status":
            return r.fulfill(json={"authenticated": False})
        if path == "/watch":
            return r.fulfill(json={"items": []})
        if path == "/watch/status":
            return r.fulfill(json={"status": {}})
        if path == "/tmdb/popular":
            return r.fulfill(json=POPULAR)
        if path == "/tmdb/latest":
            return r.fulfill(json={"movie": [], "tv": []})
        if path == "/tmdb/home":
            return r.fulfill(json={"results": []})
        if path == "/tmdb/anime":
            return r.fulfill(json=ANIME)
        if path == "/tmdb/recommendations":
            return r.fulfill(json=self.recs)
        if path == "/sync/startup":
            return r.fulfill(json={"done": True, "changed": 0})
        return r.fulfill(json={})


def rows(page):
    """[(row title, ["type:id", ...])] for Home's rows, in page order."""
    return page.evaluate("""() => [...document.querySelectorAll('#app .row')]
        .map(r => [r.querySelector('h2').textContent,
                   [...r.querySelectorAll('.card')].map(c => {
                       const it = c._item || c._statusItem;
                       return it ? it.type + ':' + it.id : '?';
                   })])""")


def last_two(page):
    return rows(page)[-2:]


def click_tab(page, level, label):
    page.click(f"#app .cat-tab[data-level='{level}']:text-is('{label}')")
    page.wait_for_timeout(150)


def open_home(page):
    page.goto(FRONTEND)
    page.wait_for_selector("#power")
    page.wait_for_function("typeof navPush === 'function'")
    page.wait_for_selector("#app .row .card", timeout=5000)
    page.wait_for_timeout(300)


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        fake = Fake()
        page = browser.new_page()
        page.add_init_script(TAURI_STUB)
        page.route("http://127.0.0.1:8790/**", fake.route)
        page.route("https://image.tmdb.org/**", lambda r: r.abort())
        open_home(page)

        r = rows(page)
        check("All: Popular first, the two recommendation rows last",
              [t for t, _ in r] == ["Popular", "Recommended for You",
                                    "Because You Watched The Rookie"], [t for t, _ in r])
        check("All: Recommended for You has every pick",
              r[-2][1] == ["tv:60059", "tv:85937", "movie:568160", "movie:693134"], r[-2])
        check("All: Because You Watched has every pick",
              r[-1][1] == ["tv:75219", "tv:58841", "tv:209867"], r[-1])
        check("asks /tmdb/recommendations, not Trakt",
              "/tmdb/recommendations" in fake.calls
              and "/trakt/recommendations" not in fake.calls, sorted(set(fake.calls)))
        page.wait_for_timeout(300)
        dots = page.evaluate("() => [...document.querySelectorAll('#svc-status .svc-dot')]"
                             ".map(d => d.title)")
        check("no Trakt dot (Trakt not signed in)", not any("Trakt" in d for d in dots), dots)
        check("no status call to Trakt", "/trakt/status" not in fake.calls)

        def because_rows():
            return [t for t, _ in rows(page) if t.startswith("Because")]

        click_tab(page, "main", "TV")
        check("TV: the last show's row, no anime",
              last_two(page) == [["Recommended for You", ["tv:60059"]],
                                 ["Because You Watched The Rookie", ["tv:75219", "tv:58841"]]],
              last_two(page))

        click_tab(page, "main", "Movies")
        check("Movies: the last movie's row (not the show watched last)",
              last_two(page) == [["Recommended for You", ["movie:693134", "movie:329865"]],
                                 ["Because You Watched Inception", ["movie:693134"]]],
              last_two(page))
        check("Movies: one Because row", because_rows() == ["Because You Watched Inception"],
              because_rows())

        click_tab(page, "main", "Anime")
        page.wait_for_selector("#app .row h2:text-is('Popular Anime')", timeout=5000)
        r = rows(page)
        check("Anime: the recommendation rows are last, from the last anime",
              r[-2:] == [["Recommended for You", ["tv:85937", "movie:568160"]],
                         ["Because You Watched Your Name.", ["tv:209867", "movie:568160"]]], r)
        check("Anime: one Because row", because_rows() == ["Because You Watched Your Name."],
              because_rows())
        click_tab(page, "sub", "Movies")
        r = rows(page)
        check("Anime > Movies: the anime movie's row",
              r[-1] == ["Because You Watched Your Name.", ["movie:568160"]], r)
        check("Anime > Movies: one title watched, no For You row",
              not [t for t, _ in r if t == "Recommended for You"], r)
        click_tab(page, "sub", "Shows")
        r = rows(page)
        check("Anime > Shows: no anime show watched, no Because row",
              not because_rows() and r[-1][0] == "Recommended for You", r)

        # Nothing watched yet: no Because row; an empty For You isn't drawn.
        click_tab(page, "sub", "All")
        click_tab(page, "main", "All")
        fake.recs = {"for_you": {}, "because": {}}
        open_home(page)
        r = rows(page)
        check("nothing watched: no recommendation rows", [t for t, _ in r] == ["Popular"], r)

        browser.close()

    failed = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
