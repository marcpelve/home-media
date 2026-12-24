"""Headless browser test of shows TMDB numbers straight through (v0.5.0).

Real season counts and numbers (the owner's anime survey): Naruto's S2 is
E53-104, S3 E105-158, S4 E159-220. The details only carry each season's
count, and the app counted every season from 1.
What it checks:
- seasonStart (watched.js) gives those numbers, and 1 for normal shows, with
  the cases backend/tests/test_seasons.py has for the backend's copy;
- picking season 2 selects E53 and Play says so;
- "Mark watched up to here" on E55 marks E53-55, Watched > "Season 2" the
  rest up to E104, and then it offers to unmark it;
- "Download season 2" sends E53-104 (it said "No aired episodes");
- a season-3 card saved as "S3 E1" by an older version opens on E105;
- the show counts as watched with its real numbers, in one go;
- a normal show (The Rookie, hm_fakes) still starts at E1.

  python desktop/tests/run_all.py continued
"""
from playwright.sync_api import sync_playwright

from hm_fakes import Checks, FakeBackend, open_page

COUNTS = {1: 52, 2: 52, 3: 54, 4: 62}
FIRST = {1: 1, 2: 53, 3: 105, 4: 159}
NARUTO = {
    "id": 46260, "_type": "tv", "media_type": "tv", "name": "Naruto", "genres": [], "overview": "",
    "first_air_date": "2002-10-03",
    "seasons": [{"season_number": 0, "episode_count": 5},
                *({"season_number": n, "episode_count": c} for n, c in COUNTS.items())],
    "last_episode_to_air": {"season_number": 4, "episode_number": 220},
}

# (season counts from season 1, last aired, each season's first number)
STARTS = [
    ([52, 52, 54, 62], (4, 220), [1, 53, 105, 159]),
    ([62, 74, 12], (3, 148), [1, 63, 137]),
    ([61, 16, 14, 39], (4, 130), [1, 62, 78, 92]),
    ([61, 16, 14, 39], (4, 131), [1, 62, 78, 92]),   # newest not counted yet
    ([32, 21, 18], (3, 71), [1, 33, 54]),
    ([25, 12, 13], (3, 13), [1, 1, 1]),              # Spy x Family
    ([170, 26], (2, 10), [1, 1]),                    # Black Clover, running
    ([12, 12], (2, 13), [1, 1]),                     # a count one behind
    ([100, 20], (2, 40), [1, 1]),                    # fits neither way
    ([10], (1, 25), [1]),
]


class Fake(FakeBackend):
    def route(self, r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        if path == "/tmdb/title/46260":
            return r.fulfill(json=NARUTO)
        if path.startswith("/tmdb/season/46260/"):
            n = int(path.rsplit("/", 1)[1])
            return r.fulfill(json={"episodes": [
                {"episode_number": e, "name": f"Episode {e}", "air_date": "2003-01-01"}
                for e in range(FIRST[n], FIRST[n] + COUNTS[n])]})
        return super().route(r)


def main():
    check = Checks()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        fake = Fake()
        page = open_page(browser, fake)
        page.on("dialog", lambda d: d.accept())

        for counts, last, firsts in STARTS:
            got = page.evaluate("""([counts, last]) => {
                const d = { seasons: [{ season_number: 0, episode_count: 4 },
                    ...counts.map((c, i) => ({ season_number: i + 1, episode_count: c }))],
                  last_episode_to_air: { season_number: last[0], episode_number: last[1] } };
                return counts.map((_, i) => seasonStart(d, i + 1));
            }""", [counts, list(last)])
            check(f"seasonStart {counts} last S{last[0]}E{last[1]}", got == firsts, got)

        def open_naruto(extra=""):
            page.evaluate("() => navPush('home', {})")
            page.evaluate("() => navPush('detail', { id: 46260, type: 'tv'%s })" % extra)
            page.wait_for_selector(".ep-card")

        def pick_season(n):
            page.click(".ep-picker .season-btn")
            page.click(f".season-list .season-item[data-season='{n}']")
            page.wait_for_selector(f".ep-card[data-ep='{FIRST[n]}']")

        def play_label():
            return page.inner_text(".ep-picker .play-btn")

        def menu(ep, item):
            page.locator(f".ep-card[data-ep='{ep}']").click(button="right")
            page.locator(".ctx-menu .ctx-item", has_text=item).first.click()

        def wait_posts(path, n):
            for _ in range(50):
                if len(fake.posts(path)) >= n:
                    break
                page.wait_for_timeout(100)
            return [c[2] for c in fake.posts(path)]

        open_naruto()
        check("season 1 opens on E1", play_label() == "Play S1 E1", play_label())
        pick_season(2)
        check("season 2 opens on E53", play_label() == "Play S2 E53", play_label())
        check("E53's card is the selected one",
              page.eval_on_selector_all(".ep-card.selected", "c => c.map((x) => x.dataset.ep)") == ["53"])

        menu(55, "Mark watched up to here")
        marks = wait_posts("/watch/complete", 1)
        check("up to here: E53-55", marks and marks[-1]["season"] == 2
              and marks[-1]["episodes"] == [53, 54, 55], marks)
        page.wait_for_timeout(200)
        page.click(".ep-picker .group-toggle:has-text('Watched')")
        page.click(".ep-picker .btn-group.open .group-item:has-text('Season 2')")
        marks = wait_posts("/watch/complete", 2)
        check("Watched > Season 2: the rest, E56-104", len(marks) == 2 and marks[-1]["season"] == 2
              and marks[-1]["episodes"] == list(range(56, 105)), marks[-1:])
        page.wait_for_timeout(200)
        texts = page.eval_on_selector_all(".group-item", "b => b.map((x) => x.textContent)")
        check("then it offers to unmark the season", "Unmark season 2" in texts, texts)

        menu(53, "Download season 2")
        sent = wait_posts("/downloads/season", 1)
        check("Download season 2 sends E53-104", sent and sent[-1]["episodes"]
              == [{"season": 2, "episode": e} for e in range(53, 105)],
              [len(b["episodes"]) for b in sent])

        open_naruto(", season: 3, episode: 1")
        page.wait_for_selector(".ep-card[data-ep='105']")
        check("an old S3 E1 opens on E105", play_label() == "Play S3 E105", play_label())

        shown = page.evaluate("""(d) => {
            const wm = {};
            for (const s of airedSeasons(d)) wm[s] = new Set(airedEpisodes(d, s));
            const all = Object.values(wm).flatMap((x) => [...x]);
            const done = showAllWatched(d, wm);
            wm[4].delete(220);
            return { all, done, less: showAllWatched(d, wm) };
        }""", NARUTO)
        check("the show is E1-220, and watched only with all of them",
              shown == {"all": list(range(1, 221)), "done": True, "less": False},
              (len(shown["all"]), shown["done"], shown["less"]))

        page.evaluate("() => navPush('detail', { id: 79744, type: 'tv' })")
        page.wait_for_selector(".ep-card[data-ep='3']")
        check("a normal show opens on E1", play_label() == "Play S1 E1", play_label())
        browser.close()
    check.finish()


if __name__ == "__main__":
    main()
