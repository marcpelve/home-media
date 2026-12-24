"""Headless browser test of the per-title source cache (v0.3.0 item 2).

What it checks: opening X (tv 79744 S1E1) -> Y (movie 79744, same id) -> X
shows each title's own sources and the third open makes no new /sources
call; a response whose echoed key doesn't match is never shown; an answer
that arrives for an episode the user has left never fills the open list,
but is kept for that episode; Refresh asks the backend with refresh=true.

Fully faked (hm_fakes.py): no backend, DB or keys needed. Each fake
source's provider names its key (e.g. "tv-79744-1-1"), shown in the row.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_source_cache.py

HM_FRONTEND overrides the frontend URL. Exit code 0 when every check passes.
"""
from playwright.sync_api import sync_playwright

from hm_fakes import Checks, FakeBackend, open_detail, open_page, settle, wait_until

check = Checks()
SETTINGS = {"play_button": "list", "play_fallback": "list"}


def list_text(page):
    page.wait_for_selector(".src-row, .picker-empty")
    return page.inner_text(".src-list")


def open_list(page):
    page.click(".play-btn")
    return list_text(page)


def close_list(page):
    page.keyboard.press("Escape")
    page.wait_for_selector(".overlay", state="detached")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # X -> Y -> X.
        be = FakeBackend(settings=SETTINGS)
        page = open_page(browser, be)
        open_detail(page, 79744, "tv")
        t = open_list(page)
        check("X: show's own sources", "tv-79744-1-1" in t and "movie" not in t, t[:80])
        close_list(page)
        open_detail(page, 79744, "movie")
        t = open_list(page)
        check("Y: movie's own sources (same id)", "movie-79744" in t and "tv-" not in t, t[:80])
        close_list(page)
        before = len(be.source_calls())
        open_detail(page, 79744, "tv")
        t = open_list(page)
        check("X again: show's sources", "tv-79744-1-1" in t and "movie" not in t, t[:80])
        check("X again: no new /sources call", len(be.source_calls()) == before == 2,
              str(be.source_calls()))
        close_list(page)

        # Refresh re-scrapes.
        page.click(".play-btn")
        list_text(page)
        before = len(be.source_calls())
        page.click(".picker-refresh")
        wait_until(page, lambda: len(be.source_calls()) > before)
        last = be.source_calls()[-1]
        check("refresh: sends refresh=true", last[2].get("refresh") is True, str(last))
        t = list_text(page)
        check("refresh: list shows the show's sources", "tv-79744-1-1" in t, t[:80])
        close_list(page)

        # Saving a setting drops the kept lists: the HDR and language ones
        # change the order (v0.4.4).
        before = len(be.source_calls())
        page.evaluate("() => putSettings({ hdr_sdr_mode: 'low_spec' })")
        open_list(page)
        settle(page)
        after = be.source_calls()[before:]
        check("setting saved: the list is asked for again", len(after) == 1, str(after))
        check("setting saved: without a new scrape",
              after and not after[-1][2].get("refresh"), str(after))
        close_list(page)
        page.close()

        # A response that echoes another key is never shown.
        be = FakeBackend(settings=SETTINGS)
        be.key_override = lambda k: dict(k, type="movie", season=None, episode=None)
        page = open_page(browser, be)
        open_detail(page, 79744, "tv")
        t = open_list(page)
        check("mismatched key: sources not shown", "tv-79744" not in t
              and page.query_selector(".src-row") is None, t[:80])
        check("mismatched key: says why", "different title" in t, t[:80])
        page.close()

        # The episode changes while the prefetch is in flight.
        be = FakeBackend(settings=SETTINGS)
        be.hold.add("sources")
        page = open_page(browser, be)
        open_detail(page, 79744, "tv")       # prefetch of E1 is held
        page.click(".ep-card[data-ep='2']")  # opens the list for E2
        wait_until(page, lambda: any(c[2].get("episode") == 2 for c in be.source_calls()))
        be.hold.discard("sources")
        be.release("sources", page)               # E1 (late) and E2 both answer
        t = list_text(page)
        check("late answer: list shows E2 only", "tv-79744-1-2" in t and "tv-79744-1-1" not in t,
              t[:80])
        close_list(page)
        n = len(be.source_calls())
        page.click(".ep-card[data-ep='1']")
        t = list_text(page)
        check("late answer: kept for E1 (no new call)",
              "tv-79744-1-1" in t and len(be.source_calls()) == n, str(be.source_calls()))
        page.close()

        browser.close()
    check.finish()


if __name__ == "__main__":
    main()
