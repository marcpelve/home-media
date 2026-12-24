"""Slow answers after you've moved on, and what Play tries first (v0.4.5,
code review 2026-12-23).

A page's data used to be drawn whenever it came, whatever was on screen by
then. Uses hm_fakes, with the slow calls held back by the test.
"""
from playwright.sync_api import sync_playwright

from hm_fakes import TITLES, Checks, FakeBackend, freeze, open_page, settle, wait_until

ROOKIE = {**TITLES[("tv", 79744)],
          "seasons": [{"season_number": s, "episode_count": 3} for s in (1, 2, 3)],
          "last_episode_to_air": {"season_number": 3, "episode_number": 3}}
LIBRARY = {"titles": [{"tmdb_id": 79744, "type": "tv", "title": "The Rookie", "file_count": 1,
                       "episodes": [{"season": 1, "episode": 1, "file_path": "x.mkv", "position_ms": 0,
                                     "duration_ms": 0, "completed": False}]}]}
check = Checks()


def start(browser):
    be = FakeBackend()
    return open_page(browser, be), be


def go(page, view, params="{}"):
    page.evaluate(f"() => navPush('{view}', {params})")


def back_home(page):
    page.evaluate("() => navBack()")
    page.wait_for_function("history.state.view === 'home'")


def leaving(browser, name, url, view, params, answer, drawn):
    """Open a screen whose data is slow, press Back, then let it answer."""
    page, _ = start(browser)
    held = []
    page.route(url, lambda r: held.append(r))
    go(page, view, params)
    wait_until(page, lambda: held)
    back_home(page)
    for r in held:
        r.fulfill(json=answer)
    settle(page)
    check(f"{name}: Back while it loads stays on Home",
          held and not page.query_selector(drawn) and page.evaluate("history.state.view") == "home")
    page.close()


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        leaving(browser, "a title", "**/tmdb/title/**", "detail", "{id: 79744, type: 'tv'}", ROOKIE, ".detail")
        leaving(browser, "search", "**/tmdb/search**", "search", "{query: 'x'}",
                {"movie": [{"id": 1, "title": "X"}], "tv": []}, ".grid")
        leaving(browser, "Library", "**/library", "library", "{}", LIBRARY, ".grid")
        leaving(browser, "a Library title", "**/library", "librarytitle", "{id: 79744, type: 'tv'}",
                LIBRARY, ".detail")

        # Home itself, left before its rows came; Back then loads it again.
        page, _ = start(browser)
        held = []
        popular = {"movie": [{"id": 5, "title": "Five", "poster_path": "/p.jpg"}], "tv": []}
        page.route("**/tmdb/popular", lambda r: held.append(r))
        page.evaluate("() => { renderHome(); }")
        wait_until(page, lambda: held)
        go(page, "downloads")
        page.wait_for_selector(".downloads-view")
        held.pop(0).fulfill(json=popular)
        settle(page)
        check("Home: its rows don't replace the next page",
              page.query_selector(".downloads-view") and not page.query_selector(".row"))
        page.unroute("**/tmdb/popular")
        page.route("**/tmdb/popular", lambda r: r.fulfill(json=popular))
        page.evaluate("() => navBack()")
        page.wait_for_selector(".row")
        check("Home: Back draws it", "Popular" in page.inner_text("#app"), page.inner_text("#app")[:80])
        page.close()

        # Season 2 answers after season 3 was picked.
        page, be = start(browser)
        slow = []

        def season(r):
            n = int(r.request.url.split("/")[-1])
            body = {"episodes": [{"episode_number": e, "name": f"S{n} ep {e}", "overview": ""}
                                 for e in (1, 2, 3)]}
            slow.append((r, body)) if n == 2 else r.fulfill(json=body)

        page.route("**/tmdb/title/**", lambda r: r.fulfill(json=ROOKIE))
        page.route("**/tmdb/season/**", season)
        go(page, "detail", "{id: 79744, type: 'tv'}")
        page.wait_for_selector(".ep-card")
        pick = "(n) => document.querySelector(`.season-item[data-season='${n}']`).click()"
        page.evaluate(pick, 2)
        wait_until(page, lambda: slow)
        page.evaluate(pick, 3)
        page.wait_for_selector(".ep-name:has-text('S3 ep')")
        for r, body in slow:
            r.fulfill(json=body)
        settle(page)
        names = page.eval_on_selector_all(".ep-name", "(a) => a.map((x) => x.textContent)")
        check("season 3's episodes stay when season 2 answers late",
              slow and page.inner_text(".season-btn") == "Season 3"
              and len(names) == 3 and all("S3" in x for x in names), names)
        page.close()

        # Playing from the Library used to replace the show's cached details.
        page, be = start(browser)
        page.route("**/library", lambda r: r.fulfill(json=LIBRARY))
        go(page, "librarytitle", "{id: 79744, type: 'tv'}")
        page.click(".ep-row .btn")
        page.wait_for_selector(".nowplaying")
        check("Now Playing names a title played from the Library",
              page.inner_text(".np-title") == "The Rookie", page.inner_text(".np-title"))
        go(page, "detail", "{id: 79744, type: 'tv'}")
        n_eps = lambda: page.locator(".ep-card").count()
        wait_until(page, lambda: n_eps() == 3)
        check("and its page still has its episodes", n_eps() == 3, n_eps())
        page.close()

        page, be = start(browser)
        freeze(page)
        asked = lambda: sum(1 for c in be.calls if c[1] == "/downloads")
        go(page, "downloads")
        page.wait_for_selector(".downloads-view")
        settle(page)
        before = asked()
        page.clock.run_for(3000)
        settle(page)
        polls = asked() - before
        back_home(page)
        before = asked()
        page.clock.run_for(9000)
        settle(page)
        # The badge asks every 10 s; the page asked every 3 s, for good.
        extra = asked() - before
        check("the Downloads page stops asking when you leave it", polls >= 1 and extra <= 1, (polls, extra))
        page.close()

        # Play: the best cached source, not one that can't play.
        def sources(cached):
            return lambda key: [{**s, "cached": i in cached}
                                for i, s in enumerate(FakeBackend.sources_for(key, 4))]

        for label, cached, fail, want in (
                ("the top one when it's cached", {0, 2}, [], ["h0"]),
                ("the best cached one when the top isn't", {2, 3}, [], ["h2"]),
                ("the next cached one, then the list's order", {1, 3}, ["h1", "h3"], ["h1", "h3", "h0"]),
                ("the list's order when none is known to be cached", set(), [], ["h0"])):
            page, be = start(browser)
            be.settings["play_fallback"] = "next"
            be.sources_override = sources(cached)
            tag = "movie-100-None-None-"
            be.fail_hashes = {tag + h: "no" for h in fail}
            go(page, "detail", "{id: 100, type: 'movie'}")
            page.click(".play-btn")
            page.wait_for_selector(".nowplaying")
            got = [h.replace(tag, "") for h in be.resolved_hashes()]
            check(f"Play tries {label}", got == want, got)
            page.close()
        browser.close()
    check.finish()


if __name__ == "__main__":
    main()
