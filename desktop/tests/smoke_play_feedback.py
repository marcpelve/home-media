"""Headless browser test of the progress shown while a source starts
(v0.3.0 item 13).

What it checks: while /sources/resolve is pending, the picked row is busy
(spinner + "Getting the stream from Torbox") and a click on another row
makes no second resolve; a failed resolve shows its reason inline (no
dialog) and the rows come back; Escape during the Torbox step closes the
list and no /play follows; once "Starting the player" begins, Escape
doesn't close the list (a late /play can't open mpv behind it); Download
mode says "Adding to downloads" and shows failures inline too. A resume
position that can't be read stops the play (starting at 0 would save over it),
but one failed read doesn't.

Fully faked (hm_fakes.py): no backend, DB or keys needed. A "slow" resolve
is one the fake holds until the test releases it.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_play_feedback.py

HM_FRONTEND overrides the frontend URL. Exit code 0 when every check passes.
"""
import re

from playwright.sync_api import sync_playwright

from hm_fakes import Checks, FakeBackend, open_detail, open_page, settle

check = Checks()
SETTINGS = {"play_button": "list", "play_fallback": "list"}
H0, H1 = "tv-79744-1-1-h0", "tv-79744-1-1-h1"


def setup(browser, **kw):
    be = FakeBackend(settings=SETTINGS)
    be.hold.add("resolve")
    for k, v in kw.items():
        setattr(be, k, v)
    page = open_page(browser, be)
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    open_detail(page, 79744, "tv")
    page.click(".play-btn")
    page.wait_for_selector(".src-row")
    return be, page, dialogs


def no_dialogs(page, dialogs):
    return not dialogs and page.evaluate("window.__dialogs.length") == 0


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # Busy row, a second click ignored, then a failure shown inline.
        be, page, dialogs = setup(browser, fail_hashes={H0: "Torbox: this torrent is dead."})
        rows = page.query_selector_all(".src-row")
        rows[0].click()
        page.wait_for_selector(".src-row.busy .spinner")
        status = page.inner_text(".src-row.busy .src-status")
        check("busy: row shows the Torbox step", "Getting the stream from Torbox" in status, status)
        n_disabled = page.locator(".src-row.disabled").count()
        check("busy: the other rows are disabled", n_disabled == 2, str(n_disabled))
        rows[1].click(force=True)
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        settle(page)
        check("busy: second pick makes no extra resolve", be.resolved_hashes() == [H0],
              str(be.resolved_hashes()))
        be.release("resolve", page)
        page.wait_for_selector(".src-error")
        err = page.inner_text(".src-row .src-error")
        check("fail: reason shown inline", "this torrent is dead" in err, err)
        check("fail: no dialog", no_dialogs(page, dialogs), str(dialogs))
        check("fail: rows enabled again", page.locator(".src-row.disabled").count() == 0)
        check("fail: list still open", page.query_selector(".overlay") is not None)
        check("fail: no /play", not be.posts("/play"), str(be.posts("/play")))
        # The next pick works and clears the busy state.
        be.hold.discard("resolve")
        page.query_selector_all(".src-row")[1].click()
        page.wait_for_selector(".nowplaying")
        check("retry: second row plays", be.resolved_hashes() == [H0, H1] and len(be.posts("/play")) == 1,
              str(be.resolved_hashes()))
        page.close()

        # Escape during the Torbox step cancels: no /play afterwards.
        be, page, dialogs = setup(browser)
        page.query_selector_all(".src-row")[0].click()
        page.wait_for_selector(".src-row.busy")
        page.keyboard.press("Escape")
        check("cancel: Escape closes the list mid-resolve", page.query_selector(".overlay") is None)
        be.release("resolve", page)
        settle(page)
        check("cancel: no /play after a late resolve", not be.posts("/play"), str(be.posts("/play")))
        check("cancel: still on the detail page", page.query_selector(".detail") is not None)
        page.close()

        # Once the player is starting, Escape doesn't close the list.
        be, page, dialogs = setup(browser)
        be.hold.discard("resolve")
        be.hold.add("play")
        page.query_selector_all(".src-row")[0].click()
        page.wait_for_function(
            "() => (document.querySelector('.src-status') || {}).textContent === 'Starting the player…'")
        page.keyboard.press("Escape")
        check("player step: Escape doesn't close the list", page.query_selector(".overlay") is not None)
        be.release("play", page)
        page.wait_for_selector(".nowplaying")
        check("player step: then Now Playing opens", True)
        page.close()

        # Download mode: its own step text, failures inline.
        be, page, dialogs = setup(browser, fail_hashes={H0: "Torbox: monthly limit."})
        page.click(".mode-seg:has-text('DL')")
        page.query_selector_all(".src-row")[0].click()
        page.wait_for_selector(".src-row.busy")
        status = page.inner_text(".src-row.busy .src-status")
        check("download: says Adding to downloads", "Adding to downloads" in status, status)
        be.release("resolve", page)
        page.wait_for_selector(".src-error")
        err = page.inner_text(".src-error")
        check("download: failure inline", "monthly limit" in err, err)
        check("download: no dialog", no_dialogs(page, dialogs), str(dialogs))
        page.close()

        # The resume position can't be read: asked twice, then nothing plays.
        for failures, plays in ((9, 0), (1, 1)):
            be, page, dialogs = setup(browser)
            be.hold.discard("resolve")
            asked = []

            def resume(route):
                asked.append(route.request.url)
                if len(asked) <= failures:
                    route.fulfill(status=500, headers={"Access-Control-Allow-Origin": "*"}, body="{}")
                else:
                    route.fallback()

            page.route(re.compile(r"/watch/progress/79744\?.*season=1&episode=1"), resume)
            page.query_selector_all(".src-row")[0].click()
            page.wait_for_selector(".nowplaying" if plays else ".src-error")
            check(f"resume read fails {failures}x: {plays} plays", len(be.posts("/play")) == plays
                  and len(asked) == 2, (len(be.posts("/play")), asked))
            if not plays:
                err = page.inner_text(".src-error")
                check("resume read fails: says so", "where you left off" in err, err)
            page.close()

        browser.close()
    check.finish()


if __name__ == "__main__":
    main()
