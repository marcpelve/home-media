"""Headless browser test of one-click Play (v0.3.0 item 1).

What it checks:
- defaults (GET /settings without the Play keys): Play resolves the top
  source and plays, without ever showing the list;
- a failed top source opens the list with that row's error (no dialog);
- play_fallback=next tries sources 1, 2, 3 ("Trying source 2 of 3"), then
  opens the list with each error; a working 2nd source just plays;
- play_button=list opens the list straight away, and refreshPlayPrefs()
  picks up a changed setting;
- no sources: the list says so; Escape in the status box cancels;
- "Sources", the episode menu's and the poster menus' "Choose source..."
  open the list (with Download), and their labels sit after Play;
- a menu's "Download" downloads the top source the same way (a failure
  opens the list set to DL, with the error).

Fully faked (hm_fakes.py): no backend, DB or keys needed.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_one_click.py

HM_FRONTEND overrides the frontend URL. Exit code 0 when every check passes.
"""
from playwright.sync_api import sync_playwright

from hm_fakes import Checks, FakeBackend, open_detail, open_page

check = Checks()
M = "movie-100-None-None"
CHOOSE = "Choose source…"

# Records whether the list was ever shown and every status text.
WATCH = """() => {
  window.__sawPicker = false; window.__status = [];
  new MutationObserver(() => {
    if (document.querySelector('.picker')) window.__sawPicker = true;
    for (const n of document.querySelectorAll('.ps-try, .ps-step')) {
      const t = n.textContent;
      if (t && window.__status[window.__status.length - 1] !== t) window.__status.push(t);
    }
  }).observe(document.body, { childList: true, subtree: true, characterData: true });
}"""


def start(browser, settings=None, n_sources=3, fail=(), typ="movie", tmdb_id=100):
    be = FakeBackend(settings=settings or {}, n_sources=n_sources)
    tag = f"tv-{tmdb_id}-1-1" if typ == "tv" else f"movie-{tmdb_id}-None-None"
    be.fail_hashes = {f"{tag}-h{i}": f"Torbox error for source {i + 1}" for i in fail}
    page = open_page(browser, be)
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    open_detail(page, tmdb_id, typ)
    page.evaluate(WATCH)
    return be, page, dialogs


def labels(page):
    return [t.strip() for t in page.locator(".ctx-item").all_text_contents()]


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # Defaults: one click plays the top source.
        be, page, dialogs = start(browser)
        label = page.inner_text(".play-btn")
        check("label: Play (no /DL)", label == "Play", label)
        check("Sources button next to Play", page.query_selector(".sources-btn") is not None)
        page.click(".play-btn")
        page.wait_for_selector(".nowplaying", timeout=8000)
        check("default: resolves sources[0]", be.resolved_hashes() == [f"{M}-h0"],
              str(be.resolved_hashes()))
        check("default: plays", len(be.posts("/play")) == 1, str(be.posts("/play")))
        body = (be.posts("/play") or [("", "", {})])[0][2] or {}
        check("/play names the title (for languages + tracking)",
              body.get("title_id") == 100 and body.get("type") == "movie", str(body))
        check("default: list never shown", not page.evaluate("window.__sawPicker"))
        st = page.evaluate("window.__status")
        check("default: status showed the steps",
              "Getting the stream from Torbox…" in st and "Starting the player…" in st, str(st))
        page.close()

        # Default fallback (list): the top source fails.
        be, page, dialogs = start(browser, fail=(0,))
        page.click(".play-btn")
        page.wait_for_selector(".src-row .src-error", timeout=8000)
        rows = page.query_selector_all(".src-row")
        err0 = rows[0].query_selector(".src-error")
        check("fallback list: row 1 shows its error",
              err0 is not None and "source 1" in err0.inner_text(), err0 and err0.inner_text())
        check("fallback list: only one resolve", be.resolved_hashes() == [f"{M}-h0"],
              str(be.resolved_hashes()))
        check("fallback list: no dialog", not dialogs and page.evaluate("window.__dialogs.length") == 0)
        check("fallback list: status box gone", page.query_selector(".play-status") is None)
        # The list works from there: pick row 2.
        rows[1].click()
        page.wait_for_selector(".nowplaying", timeout=8000)
        check("fallback list: row 2 then plays", be.resolved_hashes()[-1] == f"{M}-h1")
        page.close()

        # Fallback next: 1, 2, 3 fail, then the list with each error.
        be, page, dialogs = start(browser, settings={"play_fallback": "next"}, n_sources=4,
                                  fail=(0, 1, 2))
        page.click(".play-btn")
        page.wait_for_selector(".src-row", timeout=8000)
        page.wait_for_timeout(100)
        check("next: resolves hashes 0, 1, 2",
              be.resolved_hashes() == [f"{M}-h0", f"{M}-h1", f"{M}-h2"], str(be.resolved_hashes()))
        errs = [e.inner_text() for e in page.query_selector_all(".src-row .src-error")]
        check("next: list shows each error", len(errs) == 3 and "source 3" in errs[2], str(errs))
        st = page.evaluate("window.__status")
        check("next: says Trying source 2 of 3", "Trying source 2 of 3…" in st, str(st))
        check("next: no /play", not be.posts("/play"))
        page.close()

        # Fallback next: the 2nd source works.
        be, page, dialogs = start(browser, settings={"play_fallback": "next"}, fail=(0,))
        page.click(".play-btn")
        page.wait_for_selector(".nowplaying", timeout=8000)
        check("next: a working 2nd source plays",
              be.resolved_hashes() == [f"{M}-h0", f"{M}-h1"] and not page.evaluate("window.__sawPicker"),
              str(be.resolved_hashes()))
        page.close()

        # play_button=list: the list at once; refreshPlayPrefs picks up a change.
        be, page, dialogs = start(browser, settings={"play_button": "list"})
        page.click(".play-btn")
        page.wait_for_selector(".src-row", timeout=8000)
        check("list mode: list opens, nothing resolved", not be.resolved_hashes())
        page.keyboard.press("Escape")
        be.settings = {"play_button": "top"}
        page.evaluate("refreshPlayPrefs()")
        page.wait_for_timeout(200)
        page.click(".play-btn")
        page.wait_for_selector(".nowplaying", timeout=8000)
        check("refreshPlayPrefs: Play is one-click again", be.resolved_hashes() == [f"{M}-h0"])
        page.close()

        # No sources: the list says so.
        be, page, dialogs = start(browser, n_sources=0)
        page.click(".play-btn")
        page.wait_for_selector(".picker-empty", timeout=8000)
        check("no sources: list says so", "No sources found" in page.inner_text(".picker-empty"))
        page.close()

        # Escape in the status box while finding sources cancels.
        be = FakeBackend(settings={})
        be.hold.add("sources")
        page = open_page(browser, be)
        open_detail(page, 100, "movie")
        page.click(".play-btn")
        page.wait_for_selector(".play-status")
        txt = page.inner_text(".play-status")
        check("status: Finding sources", "Finding sources" in txt, txt)
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)
        check("status: Escape closes it", page.query_selector(".overlay") is None)
        be.hold.discard("sources")
        be.release("sources", page)
        page.wait_for_timeout(500)
        check("status: nothing resolved after cancel", not be.resolved_hashes())
        enabled = page.evaluate("() => !document.querySelector('.play-btn').disabled")
        check("status: Play enabled again", enabled)
        page.close()

        # Sources button: the list, with Download.
        be, page, dialogs = start(browser)
        page.click(".sources-btn")
        page.wait_for_selector(".src-row", timeout=8000)
        check("Sources: opens the list with DL", page.query_selector(".mode-seg:has-text('DL')") is not None)
        check("Sources: nothing resolved", not be.resolved_hashes())
        page.close()

        # Episode menu: Choose source... right after Play, opens the list for that episode.
        be, page, dialogs = start(browser, typ="tv", tmdb_id=79744)
        page.click(".ep-card[data-ep='2']", button="right")
        page.wait_for_selector(".ctx-item")
        lb = labels(page)
        check("episode menu: Play E2, Choose source...", lb[:2] == ["Play E2", CHOOSE], str(lb))
        page.click(f".ctx-item:has-text('{CHOOSE}')")
        page.wait_for_selector(".src-row", timeout=8000)
        sub = page.inner_text(".picker .muted")
        check("episode menu: list for E2, with DL",
              "Episode 2" in sub and page.query_selector(".mode-seg:has-text('DL')") is not None, sub)
        check("episode menu: nothing resolved", not be.resolved_hashes())
        page.close()

        # Download from the episode menu: the top source, like one-click Play.
        be, page, dialogs = start(browser, typ="tv", tmdb_id=79744)
        page.click(".ep-card[data-ep='2']", button="right")
        page.wait_for_selector(".ctx-item")
        lb = labels(page)
        check("episode menu: Download after Choose source...",
              lb[:3] == ["Play E2", CHOOSE, "Download"], str(lb))
        page.click(".ctx-item:has-text('Download')")
        page.wait_for_timeout(1500)
        dl = [c[2].get("hash") for c in be.posts("/downloads")]
        check("Download: adds the top source of E2", dl == ["tv-79744-1-2-h0"], str(dl))
        check("Download: nothing played", not be.posts("/play"))
        check("Download: list never shown", not page.evaluate("window.__sawPicker"))
        check("Download: status box gone, Play usable again",
              page.query_selector(".overlay") is None
              and not page.evaluate("document.querySelector('.play-btn').disabled"))
        check("Download: no dialogs", not dialogs, str(dialogs))
        page.close()

        # A failing top source opens the list set to DL, with the error.
        be = FakeBackend(settings={})
        be.fail_hashes = {"movie-100-None-None-h0": "Torbox error for source 1"}
        page = open_page(browser, be)
        page.evaluate("""async () => { const it = (await posterMenuItems({id: 100, type: 'movie'}, false))
                          .find(i => i.label === 'Download'); it.action(); }""")
        page.wait_for_selector(".src-row .src-error", timeout=8000)
        mode = page.inner_text(".mode-seg.active")
        check("poster Download fails: list in DL mode with the error",
              mode == "DL" and "Torbox error for source 1" in page.inner_text(".src-row .src-error"), mode)
        check("poster Download fails: nothing added", not be.posts("/downloads"))
        page.close()

        # Poster menus: movie card and a show in Continue Watching.
        be = FakeBackend(settings={})
        page = open_page(browser, be)
        lb = page.evaluate("async () => (await posterMenuItems({id: 100, type: 'movie'}, false))"
                           ".filter(i => !i.separator).map(i => i.label)")
        check("movie card menu: Play, Choose source...", lb[:2] == ["Play", CHOOSE], str(lb))
        page.evaluate("""async () => { const it = (await posterMenuItems({id: 100, type: 'movie'}, false))
                          .find(i => i.label === 'Choose source…'); it.action(); }""")
        page.wait_for_selector(".src-row", timeout=8000)
        check("movie card: Choose source opens the list", not be.resolved_hashes())
        page.keyboard.press("Escape")
        page.evaluate("navBack()")
        page.wait_for_timeout(300)
        lb = page.evaluate("async () => (await posterMenuItems({id: 79744, type: 'tv', season: 1,"
                           " episode: 2}, true)).filter(i => !i.separator).map(i => i.label)")
        check("continue card menu: Play S1 E2, Choose source...", lb[:2] == ["Play S1 E2", CHOOSE],
              str(lb))
        page.evaluate("""async () => { const it = (await posterMenuItems({id: 79744, type: 'tv',
                          season: 1, episode: 2}, true)).find(i => i.label === 'Choose source…');
                          it.action(); }""")
        page.wait_for_selector(".src-row", timeout=8000)
        sub = page.inner_text(".picker .muted")
        check("continue card: list for S1 E2", "Season 1, Episode 2" in sub, sub)
        check("continue card: nothing resolved", not be.resolved_hashes())
        page.close()

        browser.close()
    check.finish()


if __name__ == "__main__":
    main()
