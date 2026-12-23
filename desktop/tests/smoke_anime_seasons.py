"""Headless browser test of anime seasons on the detail page (v0.4.0, A3).

A faked Blue Box: TMDB keeps it as one season of 37 episodes (34 aired);
its layout (the backend's app/seasons.py) shows Season 1 (TMDB S1E1-25)
and Season 2 (S1E26-37). What it checks:
- the season list shows the real seasons, with a season's own name under it
  only when it says more than "Season N";
- the page opens on the episode the user is on, as shown (TMDB S1E27 ->
  Season 2, E2), and the Play button says so;
- Season 2's cards are E1-E12, and their progress comes from TMDB season 1;
- playing a card asks for sources with TMDB's numbers (S1E26);
- Blue Box's group names its seasons only "Season N", so there is no
  subtitle or heading; Mob Psycho 100's TMDB seasons have their own names
  ("Mob Psycho II"), shown under "Season 2" in the list and as a heading
  over its episodes with the aired count and year (plan B);
- Watched > "Season 2" marks only its aired episodes, S1E26-34;
- "Download season 2" (episode menu, v0.4.0) sends Season 2's aired
  episodes with TMDB's numbers and the numbers shown, after a confirm; the
  Downloads page shows the job, its failures and a Stop button;
- the Season layout choice saves "tmdb" and redraws with TMDB's one season.
A non-anime show (no layout) is covered by the other detail-page tests.

Fully faked: every backend call is answered in the browser, so no backend,
DB or keys are needed.

  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  python desktop/tests/smoke_anime_seasons.py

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


def ep(n, e, tmdb_e):
    return {"e": e, "s_tmdb": 1, "e_tmdb": tmdb_e, "name": f"Episode {tmdb_e}",
            "overview": "", "still_path": None,
            "air_date": "2025-01-01" if tmdb_e <= 34 else "2027-01-01"}


LAYOUT = {
    "group_id": "g-seasons", "group_name": "Seasons",
    "seasons": [
        {"n": 1, "name": "Season 1", "episodes": [ep(1, e, e) for e in range(1, 26)]},
        # TMDB's "Seasons" group names them just "Season 1" / "Season 2"
        # (scripts/anime_survey.py, 2026-12-09).
        {"n": 2, "name": "Season 2", "episodes": [ep(2, e, 25 + e) for e in range(1, 13)]},
    ],
}
BASE = {
    "id": 207347, "name": "Blue Box", "_type": "tv", "overview": "",
    "genres": [{"id": 16, "name": "Animation"}],
    "seasons": [{"season_number": 1, "episode_count": 37}],
    "last_episode_to_air": {"season_number": 1, "episode_number": 34},
}
TITLE = dict(BASE, layout=LAYOUT, layout_choice="auto", layout_choices=[
    {"id": "tmdb", "name": "TMDB order"},
    {"id": "group:g-seasons", "name": "Seasons", "seasons": 2},
])


# Mob Psycho 100 as TMDB has it (scripts/anime_survey.py, 2026-12-09): its
# own seasons carry names and it has no "Seasons" group, so no layout.
MOB = {
    "id": 67075, "name": "Mob Psycho 100", "_type": "tv", "overview": "",
    "genres": [{"id": 16, "name": "Animation"}],
    "seasons": [{"season_number": 0, "name": "Specials", "episode_count": 9, "air_date": "2016-09-28"},
                {"season_number": 1, "name": "Mob Psycho", "episode_count": 12, "air_date": "2016-07-12"},
                {"season_number": 2, "name": "Mob Psycho II", "episode_count": 13, "air_date": "2019-01-07"},
                {"season_number": 3, "name": "Mob Psycho III", "episode_count": 12, "air_date": "2022-10-06"}],
    "last_episode_to_air": {"season_number": 3, "episode_number": 12},
}


# Overlord as TMDB has it (scripts/anime_survey.py, 2026-12-09): season 1
# is named like the show itself, which isn't worth a heading (review
# 2026-12-09 §3).
OVERLORD = {
    "id": 64196, "name": "Overlord", "_type": "tv", "overview": "",
    "genres": [{"id": 16, "name": "Animation"}],
    "seasons": [{"season_number": 1, "name": "Overlord", "episode_count": 13, "air_date": "2015-07-07"},
                {"season_number": 2, "name": "Overlord II", "episode_count": 13, "air_date": "2018-01-09"},
                {"season_number": 3, "name": "Overlord III", "episode_count": 13, "air_date": "2018-07-10"},
                {"season_number": 4, "name": "Overlord IV", "episode_count": 13, "air_date": "2022-07-05"}],
    "last_episode_to_air": {"season_number": 4, "episode_number": 13},
}


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


class Fake:
    def __init__(self):
        self.calls = []
        self.seasons = []  # GET /downloads "seasons" (app/season_downloads.py)

    def posts(self, path):
        return [c[2] for c in self.calls if c[0] in ("POST", "PUT") and c[1] == path]

    def route(self, r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        method = r.request.method
        body = None
        if method in ("POST", "PUT"):
            try:
                body = json.loads(r.request.post_data or "{}")
            except Exception:
                body = None
        self.calls.append((method, path, body))
        if path == "/tmdb/title/207347":
            return r.fulfill(json=TITLE)
        if path == "/tmdb/title/67075":
            return r.fulfill(json=MOB)
        if path == "/tmdb/title/64196":
            return r.fulfill(json=OVERLORD)
        if path.startswith("/tmdb/season/64196/"):
            return r.fulfill(json={"episodes": [
                {"episode_number": e, "name": f"Episode {e}", "air_date": "2015-07-07"}
                for e in range(1, 14)]})
        if path == "/watch/progress/64196":
            return r.fulfill(json={})
        if path.startswith("/tmdb/season/67075/"):
            n = int(path.rsplit("/", 1)[1])
            count = {1: 12, 2: 13, 3: 12}.get(n, 0)
            return r.fulfill(json={"episodes": [
                {"episode_number": e, "name": f"Episode {e}", "air_date": "2019-01-07"}
                for e in range(1, count + 1)]})
        if path == "/watch/progress/67075":
            return r.fulfill(json={"season": 2, "episode": 1})
        if path == "/tmdb/layout/207347":
            return r.fulfill(json={"layout": None, "layout_choice": body.get("choice"),
                                   "layout_choices": TITLE["layout_choices"]})
        if path == "/tmdb/season/207347/1":
            return r.fulfill(json={"episodes": [
                {"episode_number": e, "name": f"Episode {e}", "air_date": "2025-01-01"}
                for e in range(1, 38)]})
        if path == "/watch/progress/207347":
            return r.fulfill(json={"season": 1, "episode": 27})
        if path == "/watch/progress/207347/season/1":
            return r.fulfill(json={"26": {"completed": True, "position_ms": 0, "duration_ms": 1},
                                   "27": {"completed": False, "position_ms": 300,
                                          "duration_ms": 1200}})
        if path == "/watch/progress/207347/watched":
            return r.fulfill(json={"1": list(range(1, 27))})
        if path in ("/watch/complete", "/watch/uncomplete"):
            return r.fulfill(json={"ok": True})
        if path.startswith("/sources/") and method == "POST":
            return r.fulfill(json={"sources": [], "count": 0, "key": None})
        if path == "/watch/status":
            return r.fulfill(json={"status": {}})
        if path in ("/watch", "/library"):
            return r.fulfill(json={"items": []})
        if path in ("/tmdb/popular", "/tmdb/latest"):
            return r.fulfill(json={"movie": [], "tv": []})
        if path == "/downloads/season" and method == "POST":
            return r.fulfill(json={"id": 1, "status": "running"})
        if path.startswith("/downloads/season/") and method == "DELETE":
            self.seasons = []
            return r.fulfill(json={"deleted": 1})
        if path == "/downloads":
            return r.fulfill(json={"downloads": [], "seasons": self.seasons})
        return r.fulfill(json={})


def season_items(page):
    return page.evaluate("""() => [...document.querySelectorAll('.ep-picker .season-item')]
        .map(i => ({n: i.dataset.season, text: i.childNodes[0].textContent,
                    sub: (i.querySelector('.season-sub') || {}).textContent || ''}))""")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        fake = Fake()
        page = browser.new_page()
        page.add_init_script(TAURI_STUB)
        page.route("http://127.0.0.1:8790/**", fake.route)
        page.route("https://image.tmdb.org/**", lambda r: r.abort())
        page.goto(FRONTEND)
        page.wait_for_selector("#power")
        # #power is in index.html; main.js (the last file) may not have run yet (a loaded PC).
        page.wait_for_function("typeof boot === 'function'")
        page.evaluate("() => navPush('detail', { id: 207347, type: 'tv' })")
        page.wait_for_selector(".ep-card")
        page.wait_for_timeout(300)

        items = season_items(page)
        check("two real seasons listed",
              [(i["n"], i["text"]) for i in items] == [("1", "Season 1"), ("2", "Season 2")], items)
        check("no own name when the group only says \"Season N\"",
              [i["sub"] for i in items] == ["", ""], items)
        check("opens on the episode the user is on, as shown",
              page.inner_text(".ep-picker .season-btn") == "Season 2"
              and page.inner_text(".play-btn") == "Play S2 E2",
              (page.inner_text(".ep-picker .season-btn"), page.inner_text(".play-btn")))
        head = page.inner_text(".season-head")
        check("no heading over the episodes either", head == "", head)
        labels = page.eval_on_selector_all(".ep-card .ep-name", "els => els.map(e => e.textContent)")
        check("Season 2 has E1-E12", len(labels) == 12 and labels[0].startswith("E1 ")
              and labels[-1].startswith("E12 "), labels[:2])
        state = page.evaluate("""() => [...document.querySelectorAll('.ep-card')].slice(0, 2).map(c => ({
            check: !!c.querySelector('.card-check'),
            bar: (c.querySelector('.card-progress > i') || {style: {}}).style.width || null}))""")
        check("progress comes from TMDB S1E26/E27",
              state == [{"check": True, "bar": "100%"}, {"check": False, "bar": "25%"}], state)
        progress_calls = sorted({c[1] for c in fake.calls if c[1].startswith("/watch/progress/207347/season/")})
        check("progress asked for TMDB season 1 only",
              progress_calls == ["/watch/progress/207347/season/1"], progress_calls)

        before = len(fake.posts("/sources/207347"))
        page.locator(".ep-card").first.click()
        page.wait_for_timeout(600)
        bodies = fake.posts("/sources/207347")[before:]
        check("playing S2 E1 asks for TMDB S1E26",
              any(b and b.get("season") == 1 and b.get("episode") == 26 for b in bodies), bodies)
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        if not page.query_selector(".ep-picker .season-btn"):
            page.evaluate("() => navPush('detail', { id: 207347, type: 'tv' })")
            page.wait_for_selector(".ep-card")

        # Mark season watched (Season 2): only its aired episodes, TMDB numbers.
        page.click(".ep-picker .group-toggle:has-text('Watched')")
        page.click(".ep-picker .btn-group.open .group-item:has-text('Season 2')")
        page.wait_for_timeout(500)
        marks = fake.posts("/watch/complete")
        check("Mark season watched marks TMDB S1E27-34 (E26 already watched)",
              marks and marks[-1].get("season") == 1
              and marks[-1].get("episodes") == list(range(27, 35)), marks[-1:] if marks else marks)

        # Download season 2: its aired episodes (S1E26-34), both numberings.
        dialogs = []
        page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
        page.locator(".ep-card[data-ep='3']").click(button="right")
        page.wait_for_function("() => { const m = document.querySelector('.ctx-menu'); "
                               "return m && !m.textContent.includes('Loading'); }", timeout=5000)
        page.locator(".ctx-menu .ctx-item", has_text="Download season 2").first.click()
        for _ in range(50):
            if fake.posts("/downloads/season"):
                break
            page.wait_for_timeout(100)
        sent = fake.posts("/downloads/season")
        body = sent[-1] if sent else {}
        check("asked first, with the episode count",
              dialogs and "Season 2 (9 episodes)" in dialogs[-1], dialogs)
        check("season download sends TMDB S1E26-34 shown as S2E1-9",
              body.get("title_id") == 207347 and body.get("label") == "Season 2"
              and body.get("episodes") == [{"season": 1, "episode": 25 + e, "display_season": 2,
                                            "display_episode": e} for e in range(1, 10)],
              body)

        # The Downloads page shows the job.
        fake.seasons = [{"id": 1, "title_id": 207347, "title": "Blue Box", "label": "Season 2",
                         "total": 9, "started": 3, "skipped": 1,
                         "failed": [{"episode": "S02E03", "error": "No sources found."}],
                         "current": "S02E06: finding sources", "status": "running"}]
        page.evaluate("() => navPush('downloads', {})")
        page.wait_for_selector(".dl-season")
        text = page.inner_text(".dl-season")
        check("Downloads shows the season job",
              "Blue Box \u00b7 Season 2" in text and "S02E06: finding sources" in text
              and "3 of 9 episodes started" in text and "1 already downloaded" in text
              and "S02E03: No sources found." in text, text)
        check("its bar: handled of total",
              page.eval_on_selector(".dl-season .dl-progress", "e => e.style.width") == "56%")
        page.click(".dl-season .dl-cancel:has-text('Stop')")
        page.wait_for_function("() => !document.querySelector('.dl-season')", timeout=5000)
        check("Stop asks the backend", any(c[0] == "DELETE" and c[1] == "/downloads/season/1"
                                           for c in fake.calls))
        page.evaluate("() => navPush('detail', { id: 207347, type: 'tv' })")
        page.wait_for_selector(".ep-card")
        page.wait_for_timeout(300)

        # Season layout choice -> TMDB order.
        check("Season layout choice shown", page.query_selector("#layout-choice") is not None)
        page.click("#layout-choice")
        page.click(".set-dropdown .season-item:has-text('TMDB order')")
        page.wait_for_function("document.querySelector('.ep-picker .season-btn') && "
                               "document.querySelector('.ep-picker .season-btn').textContent === 'Season 1' && "
                               "document.querySelectorAll('.ep-card').length === 37", timeout=5000)
        check("choice saved as tmdb", fake.posts("/tmdb/layout/207347")[-1:] == [{"choice": "tmdb"}],
              fake.posts("/tmdb/layout/207347"))
        check("no season name heading for a plain Season 1",
              page.inner_text(".season-head") == "", page.inner_text(".season-head"))
        items = season_items(page)
        check("TMDB order: one season of 37", [i["n"] for i in items] == ["1"]
              and page.inner_text(".play-btn") == "Play S1 E27",
              (items, page.inner_text(".play-btn")))

        # A show whose TMDB seasons have their own names.
        page.evaluate("() => navPush('detail', { id: 67075, type: 'tv' })")
        page.wait_for_function("document.querySelector('.ep-picker .season-btn') && "
                               "document.querySelector('.ep-picker .season-btn').textContent === 'Season 2'",
                               timeout=5000)
        page.wait_for_selector(".ep-card")
        items = season_items(page)
        check("TMDB season names under Season N",
              [i["sub"] for i in items] == ["Mob Psycho", "Mob Psycho II", "Mob Psycho III"], items)
        head = page.inner_text(".season-head")
        check("named season: heading with count and year",
              head.split("\n") == ["Mob Psycho II", "13 episodes \u00b7 2019"], head)

        # A season named like the show: no subtitle, no heading.
        page.evaluate("() => navPush('detail', { id: 64196, type: 'tv' })")
        page.wait_for_function("document.querySelector('.ep-picker .season-btn') && "
                               "document.querySelector('.ep-picker .season-btn').textContent === 'Season 1'",
                               timeout=5000)
        page.wait_for_selector(".ep-card")
        items = season_items(page)
        check("season 1 named like the show: no subtitle",
              [i["sub"] for i in items] == ["", "Overlord II", "Overlord III", "Overlord IV"], items)
        check("...and no heading", page.inner_text(".season-head") == "",
              page.inner_text(".season-head"))
        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
