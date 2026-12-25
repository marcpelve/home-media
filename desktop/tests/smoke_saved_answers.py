"""Headless browser test of Home drawn from saved TMDB answers: the backend
fetches the new ones behind it, and Continue Watching follows once.

What it checks:
- A new episode's card comes in by itself. The highlight stays on its card and
  in its place on the screen, the page doesn't scroll, the other cards aren't
  rebuilt, and Enter opens the highlighted title.
- It's asked for once, also when the backend has saved answers again, and it
  isn't when nothing changed. Without saved answers nothing is followed.
- Another tab keeps the new card.
- Not while a menu is open, and not while another page is open: Back shows it.
- A Continue Watching that wasn't there yet comes in above the highlighted row
  without moving it.
- Bars that reach the cards late don't scroll the page back.

Fully faked, like smoke_startup.py.
"""
import json

from playwright.sync_api import sync_playwright

from hm_fakes import FRONTEND, TAURI_STUB, Checks, freeze, settle, wait_until

check = Checks()


def tv(i, episode=1):
    return {"title_id": i, "title": f"Show {i}", "type": "tv", "poster": None, "position_ms": 0,
            "duration_ms": None, "completed": False, "season": 1, "episode": episode}


OLD = [tv(i) for i in range(1, 21)]
# Show 50 aired last night, and show 4's saved answer had the wrong episode.
NEW = [tv(1), tv(50, 7), *(tv(i, 2 if i == 4 else 1) for i in range(2, 21))]
POPULAR = {"movie": [{"id": 100 + i, "title": f"Film {i}", "poster_path": "/p.jpg"}
                     for i in range(20)], "tv": []}


class Fake:
    def __init__(self, old=OLD, refreshing=3, changed=2):
        self.items, self.refreshing, self.changed = old, refreshing, changed
        self.done = False
        self.calls = []
        self.hold_status = False
        self.held = []

    def finish(self):
        """The new answers are here."""
        self.done, self.items = True, NEW

    def route(self, r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        self.calls.append(path)
        if path == "/watch":
            return r.fulfill(json={"items": self.items, "refreshing": self.refreshing})
        if path == "/watch/refreshed":
            return r.fulfill(json={"done": self.done, "changed": self.changed if self.done else 0})
        if path == "/watch/status":
            titles = json.loads(r.request.post_data)["titles"]
            answer = {"status": {f"{t['type']}:{t['id']}": {"frac": 0.5, "done": False}
                                 for t in titles}}
            if self.hold_status:
                self.held.append((r, answer))
                return
            return r.fulfill(json=answer)
        if path == "/tmdb/popular":
            return r.fulfill(json=POPULAR)
        if path == "/tmdb/latest":
            return r.fulfill(json={"movie": [], "tv": []})
        if path == "/sync/startup":
            return r.fulfill(json={"done": True, "changed": 0})
        if path == "/downloads":
            return r.fulfill(json={"downloads": []})
        return r.fulfill(json={})

    def release(self):
        self.hold_status = False
        for r, answer in self.held:
            r.fulfill(json=answer)


def open_home(browser, fake):
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    page.add_init_script(TAURI_STUB)
    page.route("http://127.0.0.1:8790/**", fake.route)
    page.clock.install()
    page.goto(FRONTEND)
    page.wait_for_selector("#app .row")
    settle(page)
    page.clock.run_for(100)  # the cards ask for their bars
    settle(page)
    freeze(page)
    settle(page)  # a question asked in the jump ahead, so its timer is set again
    return page


def tick(page, seconds=1):
    for _ in range(seconds):
        page.clock.run_for(1000)
        settle(page)


def ids(page, row="Continue Watching"):
    return page.evaluate("""(name) => { const r = [...document.querySelectorAll('#app .row')]
      .find((x) => x.querySelector('h2').textContent === name);
      return r ? [...r.querySelectorAll('.card')].map((c) => +c.dataset.id) : null; }""", row)


def highlight(page):
    # The highlighted card grows for a moment: measured when it's done.
    return page.evaluate("""async () => { const c = document.querySelector('.focused');
      await Promise.all(c.getAnimations({ subtree: true }).map((a) => a.finished.catch(() => {})));
      const b = c.getBoundingClientRect();
      return { id: c.dataset.id, same: currentFocus() === c, x: Math.round(b.x), y: Math.round(b.y),
               scroll: Math.round(scrollY) }; }""")


def press(page, *keys):
    for k in keys:
        page.keyboard.press(k)


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        fake = Fake()
        page = open_home(browser, fake)
        press(page, "ArrowDown", *["ArrowRight"] * 3)
        page.evaluate("document.querySelectorAll('.card').forEach((c) => { c._old = true; })")
        page.evaluate("window.scrollTo(0, 200)")  # scrolled on with the wheel
        before = highlight(page)
        check("the highlight is on show 4", before["id"] == "4" and before["same"], before)
        tick(page, 3)
        check("nothing moves while the new answers aren't here",
              ids(page) == list(range(1, 21)) and fake.calls.count("/watch") == 1, ids(page))
        fake.finish()
        tick(page)
        want = [1, 50, *range(2, 21)]
        check("the new episode's card comes in by itself", ids(page) == want, ids(page))
        asked = fake.calls.count("/watch/refreshed")
        page.clock.run_for(100)  # its bar
        settle(page)
        after = highlight(page)
        check("highlight, its place and the page stay as they were", after == before, (before, after))
        fresh = page.evaluate("[...document.querySelectorAll('.card')].filter((c) => !c._old).map((c) => c.dataset.id)")
        check("no other card is rebuilt", fresh == ["50"], fresh)
        tick(page, 5)
        check("asked for once, though it has saved answers again",
              fake.calls.count("/watch") == 2, fake.calls.count("/watch"))
        check("and then left alone", fake.calls.count("/watch/refreshed") == asked,
              (asked, fake.calls.count("/watch/refreshed")))
        press(page, "ArrowRight")
        check("Right goes to the next card", highlight(page)["id"] == "5", highlight(page))
        press(page, "ArrowLeft", "Enter")
        state = page.evaluate("history.state")
        check("Enter opens the highlighted title, at its new episode", state["view"] == "detail"
              and (state["params"]["id"], state["params"]["episode"]) == (4, 2), state)
        page.close()

        fake = Fake()
        page = open_home(browser, fake)
        fake.finish()
        tick(page)
        page.locator(".cat-tab", has_text="TV").first.click()
        check("another tab has the new card too", ids(page) == want, ids(page))
        page.close()

        fake = Fake(changed=0)
        page = open_home(browser, fake)
        fake.finish()
        tick(page, 3)
        check("nothing changed: not asked again", fake.calls.count("/watch") == 1)
        page.close()

        fake = Fake(refreshing=0)
        page = open_home(browser, fake)
        tick(page, 3)
        check("no saved answers: nothing to follow", "/watch/refreshed" not in fake.calls)
        page.close()

        fake = Fake()
        page = open_home(browser, fake)
        press(page, "ArrowDown", "ArrowRight")
        highlight(page)  # at rest: a scroll closes a menu
        press(page, "ContextMenu")
        page.wait_for_selector(".ctx-menu")
        fake.finish()
        tick(page, 3)
        check("not under an open menu", ids(page) == list(range(1, 21)), ids(page))
        page.keyboard.press("Escape")
        tick(page)
        check("but once it's closed", ids(page) == want, ids(page))
        page.close()

        fake = Fake()
        page = open_home(browser, fake)
        page.evaluate("navPush('downloads', {})")
        fake.finish()
        tick(page, 2)
        check("not asked while another page is open", fake.calls.count("/watch") == 1)
        page.keyboard.press("Backspace")
        page.wait_for_selector('.card[data-id="50"]')
        check("Back shows it", ids(page) == want, ids(page))
        page.close()

        fake = Fake(old=[])
        page = open_home(browser, fake)
        press(page, "ArrowDown", "ArrowRight", "ArrowRight")
        before = highlight(page)
        check("the highlight is on Popular", before["id"] == "102" and ids(page) is None, before)
        fake.finish()
        tick(page)
        check("a first Continue Watching comes in", ids(page) == want, ids(page))
        after = highlight(page)
        check("above the highlight, which stays in its place",
              all(after[k] == before[k] for k in ("id", "same", "x", "y")), (before, after))
        page.close()

        fake = Fake(refreshing=0)
        fake.hold_status = True
        page = open_home(browser, fake)
        wait_until(page, lambda: fake.held)
        press(page, "ArrowDown")
        page.evaluate("window.scrollTo(0, 300)")
        at = page.evaluate("scrollY")
        fake.release()
        page.wait_for_selector(".card-progress")
        settle(page)
        check("late bars don't scroll the page back", at > 0 and page.evaluate("scrollY") == at,
              (at, page.evaluate("scrollY")))
        page.close()

        browser.close()
    check.finish()


if __name__ == "__main__":
    main()
