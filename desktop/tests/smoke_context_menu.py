"""Headless browser test of the card context menu, Enter-hold and mark/unmark.

What it checks: poster-card and episode-card menus, opening by
right-click / Menu key / holding Enter (and that a short Enter still
activates, on release), keyboard navigation in the menu, Mark/Unmark labels
following the selection, ticks updating straight away, "Mark watched up to
here", season marking, Play from a Continue Watching card, and a show card's
menu when TMDB can't be reached.

Fully faked: TMDB, Continue Watching and every /watch read and write are
answered in the browser from an in-memory watch store (FakeWatch), so no
backend, DB or keys are needed. The backend's own /watch behaviour is
covered by pytest.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_context_menu.py

desktop/tests/run_all.py runs it with HM_FRONTEND set. Exit code 0 when
every check passes.
"""
import os
import sys
from contextlib import contextmanager

from playwright.sync_api import sync_playwright

from hm_fakes import freeze, settle, wait_until

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


class FakeWatch:
    """The /watch state the page reads and writes: per show, {season: {ep}};
    per movie, completed or not."""

    def __init__(self):
        self.tv: dict[int, dict[int, set]] = {}
        self.movies: dict[int, bool] = {}

    def watched(self, tid):
        return {str(s): sorted(eps) for s, eps in sorted(self.tv.get(tid, {}).items()) if eps}

    def season(self, tid, season):
        return {str(e): {"completed": True, "position_ms": 0, "duration_ms": None}
                for e in sorted(self.tv.get(tid, {}).get(season, ()))}

    def mark(self, body, done):
        tid = body["title_id"]
        if body.get("type") == "movie":
            self.movies[tid] = done
            return
        show = self.tv.setdefault(tid, {})
        if not done and body.get("whole_show"):
            show.clear()
            return
        season = body.get("season")
        if not done and body.get("whole_season"):
            show.pop(season, None)
            return
        eps = body.get("episodes") or ([body["episode"]] if body.get("episode") else [])
        cur = show.setdefault(season, set())
        for e in eps:
            (cur.add if done else cur.discard)(e)


fake = FakeWatch()


def backend(path):
    """What the backend would answer for the two reads the checks use."""
    path, _, qs = path.partition("?")
    parts = path.strip("/").split("/")          # watch progress <id> [watched]
    tid = int(parts[2])
    if len(parts) == 4 and parts[3] == "watched":
        return fake.watched(tid)
    return {"completed": fake.movies.get(tid, False)}


ROOKIE = {
    "id": 79744, "name": "The Rookie", "_type": "tv", "overview": "", "genres": [],
    "vote_average": 8, "first_air_date": "2018-10-16", "poster_path": None,
    "seasons": [{"season_number": 0, "episode_count": 2},
                {"season_number": 7, "episode_count": 18},
                {"season_number": 8, "episode_count": 18}],
    "last_episode_to_air": {"season_number": 8, "episode_number": 18},
}
SEASON8 = {"episodes": [{"episode_number": n, "name": f"Episode {n}", "overview": "",
                         "still_path": None} for n in range(1, 19)]}
OPPEN = {"id": 872585, "title": "Oppenheimer", "_type": "movie", "overview": "",
         "genres": [], "vote_average": 8, "release_date": "2023-07-19", "poster_path": None}
WATCH = {"items": [
    {"title_id": 79744, "type": "tv", "title": "The Rookie", "poster": "/x.jpg",
     "season": 8, "episode": 10, "position_ms": 0, "duration_ms": None, "completed": False},
    {"title_id": 872585, "type": "movie", "title": "Oppenheimer", "poster": "/y.jpg",
     "season": None, "episode": None, "position_ms": 600000, "duration_ms": 10800000,
     "completed": False},
]}


tmdb_up = True


def route(r):
    url = r.request.url
    path = url.split("8790", 1)[1].split("?")[0]
    if path.startswith("/tmdb/title/") and not tmdb_up:
        return r.fulfill(status=503, body="")  # no TMDB key, say
    if path.startswith("/tmdb/title/79744"):
        return r.fulfill(json=ROOKIE)
    if path.startswith("/tmdb/title/872585"):
        return r.fulfill(json=OPPEN)
    if path == "/tmdb/season/79744/8":
        return r.fulfill(json=SEASON8)
    if path.startswith("/tmdb/season/"):
        return r.fulfill(json={"episodes": []})
    if path in ("/tmdb/popular", "/tmdb/latest"):
        return r.fulfill(json={"movie": [], "tv": []})
    if path == "/tmdb/home":
        return r.fulfill(json={"results": []})
    if path.startswith("/tmdb/") or path.startswith("/trakt/"):
        return r.fulfill(status=404, body="")
    if path == "/watch" and r.request.method == "GET":
        return r.fulfill(json=WATCH)
    if path in ("/watch/complete", "/watch/uncomplete"):
        fake.mark(r.request.post_data_json, path == "/watch/complete")
        return r.fulfill(json={"ok": True})
    if path == "/watch/hide":
        return r.fulfill(json={"ok": True})
    if path.startswith("/watch/progress/"):
        parts = path.strip("/").split("/")
        tid = int(parts[2])
        if len(parts) == 4 and parts[3] == "watched":
            return r.fulfill(json=fake.watched(tid))
        if len(parts) == 5 and parts[3] == "season":
            return r.fulfill(json=fake.season(tid, int(parts[4])))
        if "type=movie" in url:
            return r.fulfill(json={"completed": fake.movies.get(tid, False),
                                   "position_ms": 0, "duration_ms": None})
        return r.fulfill(status=404, body="")
    if path.startswith("/sources"):
        return r.fulfill(json={"sources": []})
    return r.fulfill(json={})


def menu_labels(pg):
    pg.wait_for_function("() => { const m = document.querySelector('.ctx-menu'); "
                         "return m && !m.textContent.includes('Loading'); }")
    return pg.eval_on_selector_all(".ctx-menu .ctx-item",
                                   "els => els.map(e => e.textContent + (e.classList.contains('disabled') ? ' (off)' : ''))")


def click_item(pg, label):
    pg.locator(".ctx-menu .ctx-item", has_text=label).first.click()


@contextmanager
def hold_enter(pg):
    """Hold Enter on a clock only this test moves (HOLD_MS is 1400), so a slow
    PC can't make it a shorter or longer hold. The body runs just before the
    menu is due, and Enter is still down afterwards."""
    freeze(pg)
    pg.keyboard.down("Enter")
    pg.clock.run_for(1300)
    yield
    pg.clock.run_for(100)
    pg.wait_for_selector(".ctx-menu")
    pg.clock.resume()


def seed():
    """Starting state: The Rookie S8 E1-9 watched, nothing else; Oppenheimer unwatched."""
    fake.tv[79744] = {8: set(range(1, 10))}
    fake.movies[872585] = False


seed()

with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 1600, "height": 1000})
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    alerts = []
    pg.on("dialog", lambda d: (alerts.append(d.message), d.dismiss()))
    posts = []
    pg.on("request", lambda rq: posts.append((rq.url.split("8790")[1], rq.post_data))
          if rq.method == "POST" and ":8790/" in rq.url else None)
    pg.route("http://127.0.0.1:8790/**", route)
    pg.clock.install()
    pg.goto(FRONTEND)
    pg.wait_for_selector(".row .card")

    # --- Home: show card menu (right-click) ---
    cards = pg.locator(".row").filter(has_text="Continue Watching").locator(".card")
    check("CW row has 2 cards", cards.count() == 2, str(cards.count()))
    rookie = cards.nth(0)
    box = rookie.bounding_box()
    rookie.click(button="right", position={"x": 20, "y": 30})
    labels = menu_labels(pg)
    check("show card menu", labels == ["Play S8 E10", "Choose source\u2026", "Download", "Open details",
                                       "Mark show watched", "Remove from Continue Watching"], labels)
    check("no episode items on show card", not any("episode" in l.lower() for l in labels))
    mb = pg.locator(".ctx-menu").bounding_box()
    check("menu opens at the cursor", abs(mb["x"] - (box["x"] + 20)) < 10 and abs(mb["y"] - (box["y"] + 30)) < 10,
          f"menu {mb['x']:.0f},{mb['y']:.0f} card {box['x']:.0f},{box['y']:.0f}")
    pg.keyboard.press("ArrowDown")
    focused = pg.evaluate("document.activeElement.textContent")
    check("arrow moves in menu", focused == "Choose source\u2026", focused)
    pg.keyboard.press("Escape")
    check("Escape closes menu", pg.locator(".ctx-menu").count() == 0)
    check("Escape didn't navigate", pg.locator(".row .card").count() >= 2)

    # --- Home: movie card menu, hold Enter (keyboard) ---
    movie = cards.nth(1)
    pg.evaluate("() => focusFromHover(document.querySelectorAll('.row .card')[1])")
    with hold_enter(pg):
        check("hold shows progress bar", movie.evaluate("e => e.classList.contains('holding')"))
        check("no menu before 1.4 s", pg.locator(".ctx-menu").count() == 0)
    labels = menu_labels(pg)
    check("movie card menu via Enter hold", labels == ["Play", "Choose source\u2026", "Download", "Open details",
                                                        "Mark watched", "Remove from Continue Watching"], labels)
    pg.keyboard.up("Enter")
    settle(pg)
    check("menu stays open after releasing Enter", pg.locator(".ctx-menu").count() == 1)
    check("release didn't navigate", pg.locator(".detail").count() == 0)
    # Mark watched from the menu (keyboard: down four times, Enter).
    pg.keyboard.press("ArrowDown")
    pg.keyboard.press("ArrowDown")
    pg.keyboard.press("ArrowDown")
    pg.keyboard.press("ArrowDown")
    pg.keyboard.press("Enter")
    wait_until(pg, lambda: fake.movies[872585])
    settle(pg)  # Continue Watching is asked for again, and redrawn
    check("movie marked via menu", backend("/watch/progress/872585?type=movie").get("completed") is True)
    pg.evaluate("() => focusFromHover(document.querySelectorAll('.row .card')[1])")
    pg.keyboard.press("ContextMenu")
    labels = menu_labels(pg)
    check("movie menu now says Unmark", "Unmark watched" in labels, labels)
    pg.keyboard.press("Escape")

    # --- Short Enter tap still activates (on release) ---
    pg.evaluate("() => focusFromHover(document.querySelectorAll('.row .card')[1])")
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".detail")
    check("Enter tap opens details", pg.locator(".detail h1").inner_text() == "Oppenheimer")
    mbtn = pg.locator(".btn-row .btn", has_text="watched")
    wait_until(pg, lambda: mbtn.inner_text() == "Unmark watched")
    check("movie button reflects state", mbtn.inner_text() == "Unmark watched", mbtn.inner_text())
    mbtn.click()
    wait_until(pg, lambda: mbtn.inner_text() == "Mark as watched")
    check("movie unmarked via button", mbtn.inner_text() == "Mark as watched"
          and backend("/watch/progress/872585?type=movie").get("completed") is False, mbtn.inner_text())

    # --- TV detail page ---
    pg.evaluate("() => navPush('detail', {id: 79744, type: 'tv', season: 8, episode: 10})")
    pg.wait_for_selector(".ep-card[data-ep='18']")
    settle(pg)
    def checked():
        return pg.eval_on_selector_all(".ep-card", "els => els.filter(e => e.querySelector('.card-check')).map(e => +e.dataset.ep)")
    check("E1-9 ticked on load", checked() == list(range(1, 10)), checked())
    # The row (v0.4.0): Download and Watched groups, closed; no episode button.
    play = pg.locator(".ep-picker .play-btn")
    toggles = pg.locator(".ep-picker .group-toggle")
    check("two groups, closed", [t.inner_text().strip() for t in toggles.all()] == ["Download", "Watched"]
          and pg.locator(".ep-picker .group-item:visible").count() == 0,
          [t.inner_text() for t in toggles.all()])
    check("no Mark episode button", pg.locator(".ep-picker button", has_text="episode").count() == 0)
    check("Play names E10", play.inner_text() == "Play S8 E10", play.inner_text())
    # Hover selects only once the mouse rests for 250 ms (crossing a card
    # doesn't).
    freeze(pg)
    pg.mouse.move(5, 5)
    pg.locator(".ep-card[data-ep='9']").hover()
    pg.clock.run_for(200)
    check("crossing E9 doesn't select it", play.inner_text() == "Play S8 E10", play.inner_text())
    pg.clock.run_for(50)
    pg.clock.resume()
    check("resting on E9 selects it; Play says so", play.inner_text() == "Play S8 E9", play.inner_text())
    watch_toggle = toggles.nth(1)
    watch_toggle.click()
    season_btn = pg.locator(".ep-picker .btn-group.open .group-item").nth(0)
    show_btn = pg.locator(".ep-picker .btn-group.open .group-item").nth(1)
    check("Watched opens: season, show", (season_btn.inner_text(), show_btn.inner_text())
          == ("Season 8", "Show"), (season_btn.inner_text(), show_btn.inner_text()))
    toggles.nth(0).click()
    items = [b.inner_text() for b in pg.locator(".ep-picker .btn-group.open .group-item").all()]
    check("Download opens (and Watched closes): episode, season", items == ["S8 E9", "Season 8"], items)
    # Watched sits right of Download's open choices; clicking it must land
    # even though Download closes (and Watched slides left) on the way.
    watch_toggle.click()
    open_now = [g.inner_text().split("\n")[0].strip() for g in pg.locator(".ep-picker .btn-group.open").all()]
    check("clicking Watched with Download open opens Watched", open_now == ["Watched"], open_now)
    toggles.nth(0).click()
    pg.mouse.click(5, 500)
    check("a click elsewhere closes it", pg.locator(".ep-picker .btn-group.open").count() == 0)
    watch_toggle.focus()
    pg.keyboard.press("Enter")
    check("Enter opens Watched and focuses its first choice",
          pg.evaluate("document.activeElement.textContent") == "Season 8",
          pg.evaluate("document.activeElement.textContent"))
    pg.keyboard.press("ArrowRight")
    check("Right moves to Show", pg.evaluate("document.activeElement.textContent") == "Show")
    pg.keyboard.press("Escape")
    check("Escape closes it, back on Watched",
          pg.locator(".ep-picker .btn-group.open").count() == 0
          and pg.evaluate("document.activeElement.textContent").startswith("Watched"))

    # Right-click E12: up to here.
    pg.locator(".ep-card[data-ep='12']").click(button="right")
    labels = menu_labels(pg)
    check("episode menu", labels == ["Play E12", "Choose source\u2026", "Download", "Download season 8",
                                     "Mark episode watched",
                                     "Mark watched up to here", "Mark season watched"], labels)
    # Hovering other cards with the menu open must not move the selection.
    selected = lambda: pg.evaluate("document.querySelector('.ep-card.selected').dataset.ep")
    sel_before = selected()
    other = pg.evaluate("""(sel) => {
        for (const c of document.querySelectorAll('.ep-card')) {
          const r = c.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
          if (![sel, '12'].includes(c.dataset.ep) && c.contains(document.elementFromPoint(x, y))) return [x, y];
        }
    }""", sel_before)
    pg.mouse.move(*other, steps=5)  # the page ignores a card the mouse didn't move onto
    pg.clock.run_for(300)
    check("hovering a card under an open menu doesn't select it", selected() == sel_before,
          (sel_before, selected()))
    click_item(pg, "Mark watched up to here")
    wait_until(pg, lambda: checked() == list(range(1, 13)))
    check("up to here ticks E10-12", checked() == list(range(1, 13)), checked())
    check("backend has 1-12", backend("/watch/progress/79744/watched") == {"8": list(range(1, 13))})
    # Unmark E5 from its menu.
    pg.locator(".ep-card[data-ep='5']").click(button="right")
    labels = menu_labels(pg)
    check("E5 menu says Unmark", labels[4] == "Unmark episode watched", labels)
    click_item(pg, "Unmark episode watched")
    wait_until(pg, lambda: 5 not in checked())
    check("E5 unticked", 5 not in checked() and 4 in checked(), checked())
    # Watched > Season 8 marks all aired.
    watch_toggle.click()
    season_btn.click()
    wait_until(pg, lambda: season_btn.inner_text() == "Unmark season 8")
    check("season marked", checked() == list(range(1, 19)), checked())
    check("season label flips", season_btn.inner_text() == "Unmark season 8", season_btn.inner_text())
    check("show still Mark (S7 unwatched)", show_btn.inner_text() == "Show", show_btn.inner_text())
    check("the group stays open after marking", pg.locator(".ep-picker .btn-group.open").count() == 1)
    # Hold Enter on a focused episode card.
    pg.locator(".ep-card[data-ep='3']").focus()
    with hold_enter(pg):
        pass
    labels = menu_labels(pg)
    check("Enter hold on episode", labels[0] == "Play E3" and "Unmark season watched" in labels, labels)
    pg.keyboard.up("Enter")
    # Keyboard: go to "Unmark season watched" with End, Enter. It can't be
    # undone, so it asks first; No leaves everything.
    pg.evaluate("""() => { window.__asked = []; window.__yes = false;
        window.confirm = (m) => { window.__asked.push(m); return window.__yes; }; }""")
    pg.keyboard.press("End")
    pg.keyboard.press("Enter")
    settle(pg)
    asked = pg.evaluate("window.__asked")
    check("unmarking a season asks, with how much it clears",
          len(asked) == 1 and "season 8" in asked[0] and "18 watched" in asked[0], asked)
    check("No keeps the season", checked() == list(range(1, 19))
          and backend("/watch/progress/79744/watched") == {"8": list(range(1, 19))}, checked())
    pg.evaluate("window.__yes = true")
    pg.locator(".ep-card[data-ep='3']").focus()
    pg.keyboard.press("ContextMenu")
    menu_labels(pg)
    pg.keyboard.press("End")
    pg.keyboard.press("Enter")
    wait_until(pg, lambda: checked() == [])
    check("season unmarked from menu", checked() == [], checked())
    check("backend season cleared", backend("/watch/progress/79744/watched") == {})
    check("focus back on the card", pg.evaluate("document.activeElement.dataset.ep") == "3",
          pg.evaluate("document.activeElement.className"))
    # The whole show, from its button: the same question.
    if not pg.locator(".ep-picker .btn-group.open").count():
        watch_toggle.click()
    show_btn.click()
    wait_until(pg, lambda: show_btn.inner_text() == "Unmark show")
    marked = sum(len(eps) for eps in backend("/watch/progress/79744/watched").values())
    pg.evaluate("() => { window.__asked = []; window.__yes = false; }")
    show_btn.click()
    settle(pg)
    asked = pg.evaluate("window.__asked")
    check("unmarking a show asks, with how much it clears",
          marked > 18 and len(asked) == 1 and f"{marked} watched" in asked[0], (marked, asked))
    check("No keeps the show", show_btn.inner_text() == "Unmark show"
          and sum(len(eps) for eps in backend("/watch/progress/79744/watched").values()) == marked)
    pg.evaluate("window.__yes = true")
    show_btn.click()
    wait_until(pg, lambda: show_btn.inner_text() == "Show")
    check("Yes unmarks it", backend("/watch/progress/79744/watched") == {})
    pg.keyboard.press("Escape")
    pg.locator(".ep-card[data-ep='3']").focus()
    # A short Enter tap on an episode card plays it (source picker opens).
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".overlay .picker")
    check("Enter tap on episode plays", pg.locator(".overlay").count() == 1)
    pg.keyboard.press("Escape")

    # --- Autoplay from the CW card menu, and back doesn't replay ---
    pg.evaluate("() => navHome()")
    pg.wait_for_selector(".row .card")
    pg.locator(".row").filter(has_text="Continue Watching").locator(".card").nth(0).click(button="right")
    menu_labels(pg)
    click_item(pg, "Play S8 E10")
    # One-click Play shows its status box first, then (no sources in the
    # fake) hands over to the source list: wait for the list itself.
    pg.wait_for_selector(".overlay .picker")
    sel = pg.evaluate("document.querySelector('.ep-card.selected') && document.querySelector('.ep-card.selected').dataset.ep")
    check("Play from card opens S8E10 sources", pg.locator(".overlay").count() == 1 and sel == "10", sel)
    check("history autoplay cleared", pg.evaluate("history.state.params.autoplay") is False)

    # --- A show card's menu without TMDB: only the watched item needs it ---
    pg.keyboard.press("Escape")
    pg.evaluate("() => { navHome(); dataCache.clear(); }")
    pg.wait_for_selector(".row .card")
    tmdb_up = False
    pg.locator(".row").filter(has_text="Continue Watching").locator(".card").nth(0).click(button="right")
    labels = menu_labels(pg)
    check("show card menu without TMDB", labels == [
        "Play S8 E10", "Choose source\u2026", "Download", "Open details",
        "Mark show watched (off)", "Remove from Continue Watching"], labels)
    posts.clear()
    item = pg.locator(".ctx-menu .ctx-item", has_text="Remove from Continue Watching")
    if item.count():
        item.click()
        wait_until(pg, lambda: any(path == "/watch/hide" for path, _ in posts))
        settle(pg)
    check("Remove works without TMDB", any(path == "/watch/hide" for path, _ in posts), posts)

    check("page errors", not errs, errs)
    check("no alerts", not alerts, alerts)
    b.close()

failed = [r for r in results if not r[1]]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
