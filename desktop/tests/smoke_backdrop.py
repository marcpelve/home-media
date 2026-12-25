"""Headless browser test of the backdrop behind the highlighted card.

- Moving along a row loads nothing for the cards passed; 150 ms after the
  highlight has come to rest, one backdrop (w1920) and one title are loaded.
- A step onto a card whose details are already here shows it at once, but not
  while moving fast.
- A details answer that comes after the highlight has moved on doesn't replace
  the new card's text.
- A title's own page shows its backdrop without waiting; leaving for Settings
  drops one that was still waiting.

Fully faked (hm_fakes.py), on the page's own clock.

  python desktop/tests/run_all.py backdrop
"""
import base64

from playwright.sync_api import sync_playwright

from hm_fakes import FRONTEND, Checks, FakeBackend, freeze, settle, wait_for_home, wait_until

check = Checks()
# A real picture: the page asks for a smaller one when this fails.
PIXEL = base64.b64decode("R0lGODlhAQABAAAAACwAAAAAAQABAA==")
FILMS = [{"id": 1000 + n, "title": f"Film {n}", "poster_path": "/p.jpg"} for n in range(12)]


class Backend(FakeBackend):
    def __init__(self):
        super().__init__()
        self.backdrops = []     # the /tmdb/backdrop addresses asked for
        self.wait_for = set()   # titles whose details are held back
        self.hold_titles = {}   # id -> its held request

    def route(self, r):
        path = r.request.url.split("8790", 1)[1]
        if path.startswith("/tmdb/backdrop/"):
            self.backdrops.append(path)
            return r.fulfill(body=PIXEL, content_type="image/gif")
        if path == "/tmdb/popular":
            return r.fulfill(json={"movie": FILMS, "tv": []})
        if path.startswith("/tmdb/title/10"):
            self.calls.append(("GET", path, None))
            n = int(path.split("/")[3].split("?")[0])
            if n in self.wait_for:
                self.hold_titles[n] = r
                return None
            return self.answer(r, n)
        return super().route(r)

    @staticmethod
    def answer(r, n):
        r.fulfill(json={"id": n, "_type": "movie", "title": f"Film {n - 1000}", "genres": [],
                        "overview": f"About {n}", "release_date": "2020-01-01"})

    def loaded(self):
        """How many titles and backdrops were asked for."""
        return sum("/tmdb/title/" in c[1] for c in self.calls), len(self.backdrops)


def hero(page):
    return page.locator(".hero-synopsis").inner_text()


def focused(page):
    return page.evaluate("() => (currentFocus() || {dataset: {}}).dataset.id")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        backend = Backend()
        page = browser.new_page()
        backend.install(page)
        page.clock.install()
        page.goto(FRONTEND)
        wait_for_home(page)
        page.wait_for_selector('.card[data-id="1000"]')
        settle(page)
        freeze(page)

        page.keyboard.press("ArrowDown")
        for _ in range(8):
            page.keyboard.press("ArrowRight")
        settle(page)
        check("the highlight moved along", focused(page) == "1008", str(focused(page)))
        check("nothing loaded on the way", backend.loaded() == (0, 0), str(backend.loaded()))
        page.clock.run_for(149)
        settle(page)
        check("nothing before 150 ms", backend.loaded() == (0, 0), str(backend.loaded()))
        page.clock.run_for(1)
        wait_until(page, lambda: backend.loaded() == (1, 1))
        settle(page)
        check("one title and one backdrop at rest", backend.loaded() == (1, 1), str(backend.loaded()))
        check("the full size", "/1008?" in backend.backdrops[0] and "size=w1920" in backend.backdrops[0],
              backend.backdrops[0])
        check("its text is shown", hero(page) == "About 1008", hero(page))

        page.keyboard.press("ArrowRight")
        page.clock.run_for(150)
        wait_until(page, lambda: hero(page) == "About 1009")
        page.clock.run_for(150)
        page.keyboard.press("ArrowLeft")
        check("a card already seen shows at once", hero(page) == "About 1008", hero(page))
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("ArrowRight")
        settle(page)
        check("but not in passing", hero(page) == "About 1008", hero(page))
        page.clock.run_for(150)
        check("then at rest", hero(page) == "About 1009", hero(page))

        # 1010's details come only after the highlight is back on 1009.
        backend.wait_for.add(1010)
        page.keyboard.press("ArrowRight")
        page.clock.run_for(150)
        wait_until(page, lambda: 1010 in backend.hold_titles)
        page.clock.run_for(150)
        page.keyboard.press("ArrowLeft")
        backend.answer(backend.hold_titles[1010], 1010)
        settle(page)
        check("a late answer doesn't replace the text", hero(page) == "About 1009", hero(page))

        # A title's page: no wait, whatever was still waiting.
        backend.wait_for.clear()
        before = len(backend.backdrops)
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("Enter")
        page.wait_for_selector(".detail")
        settle(page)
        after = backend.backdrops[before:]
        check("a title's page shows its own at once", [b.split("?")[0] for b in after]
              == ["/tmdb/backdrop/1007"], str(after))
        page.clock.run_for(500)
        page.keyboard.press("Backspace")
        page.wait_for_selector('.card[data-id="1007"]')
        page.clock.run_for(500)
        settle(page)

        before = backend.loaded()
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("s")
        page.wait_for_selector(".settings")
        page.clock.run_for(500)
        settle(page)
        check("leaving for Settings drops a waiting one", backend.loaded() == before,
              f"{before} -> {backend.loaded()}")
        browser.close()
    check.finish()


if __name__ == "__main__":
    main()
