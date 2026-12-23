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
port). Takes about 20 s (the screen polls every 2 s). Exit code 0 when every
check passes.
"""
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
    page.goto(FRONTEND)
    page.wait_for_selector("#power")
    # #power is in index.html; main.js (the last file) may not have run yet (a loaded PC).
    page.wait_for_function("typeof boot === 'function'")
    page.evaluate("""() => {
      cacheSet(detailKey(79744, "tv"), { id: 79744, _type: "tv", name: "The Rookie" });
      navPush("nowplaying", { id: 79744, type: "tv", source: { quality: "1080p" },
                              season: 8, episode: 10 });
    }""")
    page.wait_for_selector(".nowplaying")
    return page, posts


PLAYING = {"playing": True, "ended": False, "error": None,
           "time_pos": 100.0, "duration": 2700.0, "pause": False}


def view(page):
    return page.evaluate("() => history.state && history.state.view")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # Plays for a few polls, then the backend reports the end of file.
        ended = dict(PLAYING, playing=False, ended=True, time_pos=None)
        page, posts = open_now_playing(browser, [PLAYING, PLAYING, PLAYING, ended])
        page.wait_for_timeout(4500)
        check("playing: shows the position", "1:40" in page.inner_text(".nowplaying"),
              page.inner_text(".nowplaying")[:80])
        check("playing: no /play/progress saves from the screen",
              "/play/progress" not in posts, str(posts))
        try:
            page.wait_for_selector(".nowplaying", state="detached", timeout=8000)
            left = True
        except Exception:
            left = False
        check("ended: leaves Now Playing by itself", left)
        check("ended: back on the previous screen", view(page) != "nowplaying", str(view(page)))
        check("ended: no save calls (the backend saved)", "/play/progress" not in posts,
              str(posts))
        page.close()

        # mpv closed with its own keys: the watcher reports playing false.
        closed = dict(PLAYING, playing=False, ended=False)
        page, posts = open_now_playing(browser, [PLAYING, closed])
        try:
            page.wait_for_selector(".nowplaying", state="detached", timeout=8000)
            left = True
        except Exception:
            left = False
        check("closed with q: leaves Now Playing", left)
        page.close()

        # A file that never played.
        failed = {"playing": False, "ended": True, "error": "Couldn't play this file",
                  "time_pos": None, "duration": None, "pause": None}
        page, posts = open_now_playing(browser, [failed])
        page.wait_for_selector(".np-error", timeout=6000)
        check("load error: says Couldn't play this file",
              "Couldn't play this file" in page.inner_text(".np-error"))
        page.wait_for_timeout(2500)
        check("load error: stays on the screen", view(page) == "nowplaying", str(view(page)))
        focused = page.evaluate("() => document.activeElement && document.activeElement.textContent")
        check("load error: Back button has focus", focused == "Back", str(focused))
        page.close()

        # Stop: only /play/quit, which saves on the backend.
        page, posts = open_now_playing(browser, [PLAYING])
        page.wait_for_timeout(2500)
        page.click(".np-controls .btn")
        page.wait_for_selector(".nowplaying", state="detached", timeout=5000)
        check("stop: sends /play/quit", "/play/quit" in posts, str(posts))
        check("stop: no /play/progress", "/play/progress" not in posts, str(posts))
        page.close()

        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
