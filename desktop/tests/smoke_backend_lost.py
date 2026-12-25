"""Headless browser test of the backend dying while the window is open.

- It's started again soon (the shell does that): what the page was asking for
  is asked once more and drawn, with a note. A call that changes something is
  not sent twice.
- It stays away: after 20 s "The backend stopped." with Retry, which asks the
  shell to start it (start_backend). When it answers, the page that was open
  is drawn again, and Back finds Home. Without Retry too.
- Now Playing leaves when the new backend says nothing plays.
- Quitting doesn't wait for a backend that isn't there.
- "Backend didn't start." at launch: Retry asks the shell as well.

Fully faked (hm_fakes.py): "dead" means every request fails to connect.

  python desktop/tests/run_all.py backend_lost
"""
from playwright.sync_api import sync_playwright

from hm_fakes import FRONTEND, Checks, FakeBackend, freeze, settle, wait_for_home, wait_until

check = Checks()
INVOKED = """
window.__invokes = [];
const invoke = window.__TAURI_INTERNALS__.invoke;
window.__TAURI_INTERNALS__.invoke = (cmd, args) => { window.__invokes.push(cmd); return invoke(cmd, args); };
window.confirm = () => true;
"""


class Backend(FakeBackend):
    dead = False
    playing = True
    refused = 0

    def route(self, r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        if self.dead:
            self.refused += 1
            self.calls.append(("refused", path, None))
            return r.abort("connectionrefused")
        if path == "/tmdb/popular":
            return r.fulfill(json={"movie": [{"id": 100, "title": "Movie X", "poster_path": "/p.jpg"}],
                                   "tv": []})
        if path == "/play/position" and not self.playing:
            return r.fulfill(json={"playing": False, "ended": False, "error": None})
        return super().route(r)

    def asked(self, path):
        return sum(1 for c in self.calls if c[1] == path)


def start(browser, dead=False):
    be = Backend()
    be.dead = dead
    page = browser.new_page()
    be.install(page)
    page.add_init_script(INVOKED)
    page.clock.install()
    page.goto(FRONTEND)
    if not dead:
        wait_for_home(page)
        page.wait_for_selector(".card")
        settle(page)
    return page, be


def invoked(page, cmd):
    return page.evaluate("(c) => window.__invokes.filter((i) => i === c).length", cmd)


def boot_text(page):
    box = page.locator("#app .boot")
    return box.inner_text() if box.count() else ""


def pass_time(page, seconds):
    """The page's clock, in steps: failed requests come back in between."""
    for _ in range(seconds):
        page.clock.run_for(1000)
        page.wait_for_timeout(5)
    settle(page)


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # Back within a second or two.
        page, be = start(browser)
        freeze(page)
        be.dead = True
        page.evaluate("() => navPush('detail', { id: 100, type: 'movie' })")
        wait_until(page, lambda: be.asked("/health") >= 2)
        page.evaluate("""() => { window.__post = 'waiting';
            api('/watch/status', { method: 'POST', body: '{}' }).then(
              () => { window.__post = 'sent'; }, () => { window.__post = 'failed'; }); }""")
        page.wait_for_function("window.__post !== 'waiting'")
        check("a change isn't kept waiting or sent again", page.evaluate("window.__post") == "failed")
        pass_time(page, 1)
        be.dead = False
        page.clock.run_for(200)
        page.wait_for_selector(".detail")
        check("the page that was asked for is drawn", "Movie X" in page.locator(".detail").inner_text())
        toast = page.locator(".app-toast")
        check("with a note", "started again" in toast.inner_text(), toast.inner_text())
        check("no error page", boot_text(page) == "")
        check("the shell isn't asked", invoked(page, "start_backend") == 0)
        page.close()

        # It stays away, and Retry.
        page, be = start(browser)
        page.evaluate("() => navPush('detail', { id: 100, type: 'movie' })")
        page.wait_for_selector(".detail")
        settle(page)
        freeze(page)
        be.dead = True
        pass_time(page, 12)  # the downloads badge asks every 10 s
        check("nothing said yet", boot_text(page) == "" and be.asked("/health") > 1, boot_text(page))
        pass_time(page, 24)
        check("says that it stopped", "The backend stopped." in boot_text(page), boot_text(page))
        check("Retry has the highlight", page.evaluate("() => currentFocus()?.textContent") == "Retry")
        page.keyboard.press("Enter")
        check("Retry asks the shell for one", invoked(page, "start_backend") == 1)
        pass_time(page, 2)
        check("starting", boot_text(page) == "Starting...", boot_text(page))
        be.dead = False
        page.clock.run_for(200)
        page.wait_for_selector(".detail")
        check("the open page is drawn again", "Movie X" in page.locator(".detail").inner_text())
        page.keyboard.press("Backspace")
        page.wait_for_selector(".card")
        check("Back finds Home", boot_text(page) == "")

        # Away again, and back without Retry (a dev backend started by hand).
        be.dead = True
        pass_time(page, 40)
        check("says so again", "The backend stopped." in boot_text(page), boot_text(page))
        be.dead = False
        pass_time(page, 12)
        page.wait_for_selector(".card")
        check("comes back by itself", boot_text(page) == "")
        page.close()

        # A film was playing.
        page, be = start(browser)
        page.evaluate("() => navPush('nowplaying', { id: 100, type: 'movie', source: {} })")
        page.wait_for_selector(".nowplaying")
        freeze(page)
        be.dead = True
        pass_time(page, 4)
        be.dead, be.playing = False, False
        pass_time(page, 3)
        page.wait_for_selector(".card")
        check("Now Playing leaves", page.locator(".nowplaying").count() == 0)
        page.close()

        # Quitting with no backend, noticed or not.
        page, be = start(browser)
        be.dead = True
        page.click("#power")
        page.wait_for_function("window.__invokes.includes('quit_app')", timeout=15000)
        check("quits although the backend just died", True)
        page.close()
        page, be = start(browser)
        freeze(page)
        be.dead = True
        pass_time(page, 40)
        before = be.refused
        page.evaluate("() => { window.__quitFromShell(); }")
        check("quits at once when it's known to be gone", invoked(page, "quit_app") == 1
              and be.refused == before)
        page.close()

        # Never started at all.
        page, be = start(browser, dead=True)
        wait_until(page, lambda: be.asked("/health"))
        freeze(page)
        pass_time(page, 22)
        check("says that it didn't start", "Backend didn't start." in boot_text(page), boot_text(page))
        page.keyboard.press("Enter")
        check("Retry asks the shell here too", invoked(page, "start_backend") == 1)
        be.dead = False
        page.clock.run_for(500)
        page.wait_for_selector(".card")
        check("and gets to Home", boot_text(page) == "")
        page.close()
        browser.close()
    check.finish()


if __name__ == "__main__":
    main()
