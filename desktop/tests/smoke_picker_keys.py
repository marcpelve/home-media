"""Headless browser test of the source list's keyboard (v0.3.0 item 14).

What it checks, keyboard only: from the Play button, ArrowDown + Enter picks
the 2nd row; Escape closes the list and gives focus back to the Play button
(show and movie); from an episode card, Escape gives focus back to that
card; while the list is open, Enter never starts a second source lookup.

Fully faked (hm_fakes.py): no backend, DB or keys needed.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_picker_keys.py

HM_FRONTEND overrides the frontend URL. Exit code 0 when every check passes.
"""
from playwright.sync_api import sync_playwright

from hm_fakes import Checks, FakeBackend, open_detail, open_page

check = Checks()
# The list is what Play opens in "list" mode (item 1's setting).
SETTINGS = {"play_button": "list", "play_fallback": "list"}


def active(page):
    return page.evaluate("""() => {
      const a = document.activeElement;
      if (!a) return "";
      return (a.className || a.tagName) + "|" + (a.dataset && a.dataset.ep || "") + "|" + a.textContent.slice(0, 30);
    }""")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # Show: Play button -> list -> ArrowDown + Enter plays row 2.
        be = FakeBackend(settings=SETTINGS)
        page = open_page(browser, be)
        open_detail(page, 79744, "tv")
        page.focus(".play-btn")
        page.keyboard.press("Enter")
        page.wait_for_selector(".src-row")
        page.wait_for_timeout(100)
        first = page.evaluate("() => document.activeElement.classList.contains('src-row')")
        check("show: first row has focus once the list fills", first, active(page))
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        page.wait_for_timeout(500)
        hashes = be.resolved_hashes()
        check("show: ArrowDown + Enter resolves the 2nd row", hashes == ["tv-79744-1-1-h1"],
              str(hashes))
        check("show: one source lookup (the prefetch)", len(be.source_calls()) == 1,
              str(be.source_calls()))
        page.close()

        # Cancel and Refresh sit side by side: Right/Left move between them,
        # Up from either goes back to the last row.
        be = FakeBackend(settings=SETTINGS)
        page = open_page(browser, be)
        open_detail(page, 79744, "tv")
        page.focus(".play-btn")
        page.keyboard.press("Enter")
        page.wait_for_selector(".src-row")
        page.wait_for_timeout(100)
        for _ in range(6):
            page.keyboard.press("ArrowDown")
        txt = lambda: page.evaluate("document.activeElement.textContent.trim()")
        check("bottom: Down reaches Cancel and stops there", txt() == "Cancel", txt())
        page.keyboard.press("ArrowRight")
        check("bottom: Right from Cancel goes to Refresh", txt() == "Refresh", txt())
        page.keyboard.press("ArrowLeft")
        check("bottom: Left from Refresh goes back to Cancel", txt() == "Cancel", txt())
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowUp")
        last = page.evaluate("() => { const r = [...document.querySelectorAll('.src-row')]; "
                             "return document.activeElement === r[r.length - 1]; }")
        check("bottom: Up from Refresh goes to the last row", last, active(page))
        page.close()

        # Show: Escape closes the list and Play has focus again.
        be = FakeBackend(settings=SETTINGS)
        page = open_page(browser, be)
        open_detail(page, 79744, "tv")
        page.focus(".play-btn")
        page.keyboard.press("Enter")
        page.wait_for_selector(".src-row")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)
        check("show: Escape closes the list", page.query_selector(".overlay") is None)
        on_play = page.evaluate("() => document.activeElement.classList.contains('play-btn')")
        check("show: Play button has focus again", on_play, active(page))
        label = page.inner_text(".play-btn")
        check("show: Play label restored with the episode", "S1 E1" in label, label)
        check("show: nothing resolved", be.resolved_hashes() == [], str(be.resolved_hashes()))

        # Episode card: Enter opens the list for that episode, Escape returns there.
        page.focus(".ep-card[data-ep='2']")
        page.keyboard.press("Enter")
        page.wait_for_selector(".src-row")
        page.wait_for_timeout(100)
        sub = page.inner_text(".picker .muted")
        check("card: list is for episode 2", "Episode 2" in sub, sub)
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)
        on_card = page.evaluate("() => document.activeElement.dataset.ep === '2'")
        check("card: Escape returns focus to the card", on_card, active(page))
        # Backspace closes too.
        page.keyboard.press("Enter")
        page.wait_for_selector(".src-row")
        page.keyboard.press("Backspace")
        page.wait_for_timeout(100)
        check("card: Backspace closes the list, stays on the page",
              page.query_selector(".overlay") is None and page.query_selector(".detail") is not None)
        page.close()

        # While the list is open (still loading), Enter never starts a second lookup.
        be = FakeBackend(settings=SETTINGS)
        be.hold.add("sources")
        page = open_page(browser, be)
        open_detail(page, 79744, "tv")
        page.focus(".play-btn")
        page.keyboard.press("Enter")
        page.wait_for_selector(".overlay")
        for _ in range(3):
            page.keyboard.press("Enter")
            page.wait_for_timeout(50)
        page.keyboard.press("ArrowUp")
        for _ in range(3):
            page.keyboard.press("Enter")
            page.wait_for_timeout(50)
        n = len(be.source_calls())
        check("loading: Enter makes no second /sources call", n == 1, str(be.source_calls()))
        be.release("sources", page)
        page.close()

        # Movie: the focus map's Play (no real focus) gets focus back too.
        be = FakeBackend(settings=SETTINGS)
        page = open_page(browser, be)
        open_detail(page, 100, "movie")
        page.evaluate("() => { const b = document.querySelector('.play-btn'); focusFromHover(b); }")
        page.keyboard.press("Enter")
        page.wait_for_selector(".src-row")
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)
        st = page.evaluate("""() => { const b = document.querySelector('.play-btn');
          return document.activeElement === b || b.classList.contains('focused'); }""")
        check("movie: Escape gives focus back to Play", st, active(page))
        page.close()

        browser.close()
    check.finish()


if __name__ == "__main__":
    main()
