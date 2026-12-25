"""Headless browser test of the Now Playing screen (v0.3.0 items 3 and 6).

What it checks: the screen only displays, saving is the backend's job (no
/play/progress calls while playing, Stop sends only /play/quit); when the
backend reports the file ended, or mpv was closed with its own keys, the
screen goes back to where you were; a file that never played shows
"Couldn't play this file" and waits on a focused Back button.

Fully faked: every backend call is answered in the browser and the Tauri
bridge is a stub, so no backend, DB or keys are needed.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_nowplaying.py

HM_FRONTEND overrides the frontend URL (the test runner serves on a free
port). The page's clock is Playwright's, so the 2 s between the screen's polls
take no time. Exit code 0 when every check passes.
"""
import os
import sys

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from hm_fakes import freeze, settle, wait_for_home

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []

TAURI_STUB = """
window.__TAURI_INTERNALS__ = {
  invoke: (cmd) => Promise.resolve(cmd === "app_get_version" ? "0.0.0" : null),
};
"""


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def open_now_playing(browser, positions):
    """Home -> Now Playing; /play/position answers from *positions* in turn
    (the last one repeats). Returns (page, posts)."""
    posts = []
    seq = list(positions)
    page = browser.new_page()
    page.add_init_script(TAURI_STUB)

    def route(r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        if r.request.method == "POST":
            posts.append(path)
        if path == "/play/position":
            p = seq.pop(0) if len(seq) > 1 else seq[0]
            return r.fulfill(json=p)
        if path == "/play/quit":
            return r.fulfill(json={"stopped": True})
        if path in ("/tmdb/popular", "/tmdb/latest"):
            return r.fulfill(json={"movie": [], "tv": []})
        if path in ("/watch/continue", "/library"):
            return r.fulfill(json={"items": []})
        return r.fulfill(json={})

    page.route("http://127.0.0.1:8790/**", route)
    page.clock.install()
    page.goto(FRONTEND)
    wait_for_home(page)
    freeze(page)  # the screen polls only when poll() says so
    page.evaluate("""() => {
      cacheSet(detailKey(79744, "tv"), { id: 79744, _type: "tv", name: "The Rookie" });
      navPush("nowplaying", { id: 79744, type: "tv", source: { quality: "1080p" },
                              season: 8, episode: 10 });
    }""")
    page.wait_for_selector(".nowplaying")
    return page, posts


def left_screen(page):
    try:
        page.wait_for_selector(".nowplaying", state="detached", timeout=15000)
        return True
    except PlaywrightTimeout:
        return False


PLAYING = {"playing": True, "ended": False, "error": None,
           "time_pos": 100.0, "duration": 2700.0, "pause": False}


def poll(page, times=1):
    """The screen's next poll(s) of /play/position, 2 s apart, and what it
    does with the answer. One that no longer polls just gets the time."""
    for _ in range(times):
        page.clock.run_for(2000)
        settle(page)


def view(page):
    return page.evaluate("() => history.state && history.state.view")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # Plays for a few polls, then the backend reports the end of file.
        ended = dict(PLAYING, playing=False, ended=True, time_pos=None)
        page, posts = open_now_playing(browser, [PLAYING, PLAYING, PLAYING, ended])
        poll(page, 3)
        check("playing: shows the position", "1:40" in page.inner_text(".nowplaying"),
              page.inner_text(".nowplaying")[:80])
        check("playing: no /play/progress saves from the screen",
              "/play/progress" not in posts, str(posts))
        poll(page)
        check("ended: leaves Now Playing by itself", left_screen(page))
        check("ended: back on the previous screen", view(page) != "nowplaying", str(view(page)))
        check("ended: no save calls (the backend saved)", "/play/progress" not in posts,
              str(posts))
        page.close()

        # mpv closed with its own keys: the watcher reports playing false.
        closed = dict(PLAYING, playing=False, ended=False)
        page, posts = open_now_playing(browser, [PLAYING, closed])
        poll(page)
        check("playing: stays on the screen", view(page) == "nowplaying", str(view(page)))
        poll(page)
        check("closed with q: leaves Now Playing", left_screen(page))
        page.close()

        # A file that never played.
        failed = {"playing": False, "ended": True, "error": "Couldn't play this file",
                  "time_pos": None, "duration": None, "pause": None}
        page, posts = open_now_playing(browser, [failed])
        poll(page)
        page.wait_for_selector(".np-error")
        check("load error: says Couldn't play this file",
              "Couldn't play this file" in page.inner_text(".np-error"))
        poll(page, 2)
        check("load error: stays on the screen", view(page) == "nowplaying", str(view(page)))
        focused = page.evaluate("() => document.activeElement && document.activeElement.textContent")
        check("load error: Back button has focus", focused == "Back", str(focused))
        page.close()

        # Play next (v0.5.0): the button once there's a next episode, then
        # the screen follows to it.
        ep = lambda n: {"title_id": 79744, "type": "tv", "season": 8, "episode": n}
        nxt = lambda n, **kw: {"season": 8, "episode": n, "label": f"S8 E{n}",
                               "starting": False, "error": None, **kw}
        steps = [dict(PLAYING, playing_now=ep(10), next=None, source=None)]
        page, posts = open_now_playing(browser, steps)
        poll(page)
        check("next: no button before there is one", page.locator(".np-next").count() == 0)
        steps_now = dict(PLAYING, playing_now=ep(10), next=nxt(11), source=None)
        page.unroute("http://127.0.0.1:8790/**")
        state = {"p": steps_now, "fail": False}

        def route(r):
            path = r.request.url.split("8790", 1)[1].split("?")[0]
            if r.request.method == "POST":
                posts.append(path)
            if path == "/play/position":
                return r.fulfill(json=state["p"])
            if path == "/play/next":
                state["p"] = dict(steps_now, next=nxt(11, starting=True))
            if path.startswith("/watch/progress"):
                return r.fulfill(json={"season": 8, "episode": 12})
            return r.fulfill(json={})

        page.route("http://127.0.0.1:8790/**", route)
        poll(page)
        page.wait_for_selector(".np-next")
        check("next: the button names the episode",
              page.inner_text(".np-next") == "Next episode (S8 E11)", page.inner_text(".np-next"))
        page.keyboard.press("ArrowRight")
        page.keyboard.press("Enter")
        settle(page)
        poll(page)
        check("next: the arrow keys and Enter reach it", "/play/next" in posts, str(posts))
        check("next: says it's starting", "Starting S8 E11" in page.inner_text(".nowplaying")
              and page.locator(".np-next").is_disabled(), page.inner_text(".nowplaying"))
        state["p"] = dict(PLAYING, playing_now=ep(11), next=nxt(12), time_pos=5.0,
                          source={"quality": "4K", "size": 9.5, "provider": "nyaa"})
        poll(page)
        txt = page.inner_text(".nowplaying")
        check("next: the screen follows", "Season 8, Episode 11" in txt and "4K" in txt
              and "9.5 GB" in txt and "S8 E12" in txt and "Starting" not in txt, txt)
        check("next: what quitting saves is the new episode",
              page.evaluate("() => nowPlaying.episode") == 11)
        check("next: the show's page opens on it", page.evaluate(
            "() => playedOn && playedOn.left.has('8:10') && playedOn.episode === 11"))
        state["p"] = dict(state["p"], next=nxt(12, error="no sources found"))
        poll(page)
        check("next: says why it couldn't", "Couldn't get S8 E12: no sources found"
              in page.inner_text(".nowplaying") and page.locator(".np-next").is_enabled())
        page.screenshot(path=os.environ["HM_SHOT"]) if os.environ.get("HM_SHOT") else None
        page.close()

        # Stop: only /play/quit, which saves on the backend.
        page, posts = open_now_playing(browser, [PLAYING])
        poll(page)
        page.click(".np-controls .btn")
        page.wait_for_selector(".nowplaying", state="detached")
        check("stop: sends /play/quit", "/play/quit" in posts, str(posts))
        check("stop: no /play/progress", "/play/progress" not in posts, str(posts))
        page.close()

        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
