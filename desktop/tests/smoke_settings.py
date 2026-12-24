"""Headless browser test of Settings in categories (v0.3.0 item 12) and the
update bubble (item 24).

What it checks: Settings opens on a rail of five categories and loads only
the open category's routes (Storage shares one /config); Up/Down on the rail
switch category, Right goes into the pane, Up/Down move within a card (and
on to the card below/above), Right/Left move from card to card (Left from
the first card returns to the rail), Backspace returns to the rail and
Backspace on the rail goes back; the language lists
open with Enter like the season selector; typing "s" in a text field stays in the field; a top-bar dot's "Open
Settings" lands on the right category with the panel highlighted; problem
dots flag their category on the rail; the last category is reopened. The
Play button panel (item 1) and the Language panel (item 4) save the right
keys, and "If it fails" only shows for "Play the top source". The
update bubble: an update shows an amber dot naming the version, none or a
failed check shows nothing (a failure logs a warning), and the check runs
again after 12 hours.

Fully faked: every backend call is answered in the browser and the Tauri
bridge is a stub, so no backend, DB or keys are needed.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_settings.py

HM_FRONTEND overrides the frontend URL (run_all.py serves on a free port).
Exit code 0 when every check passes.
"""
import os
import sys

from playwright.sync_api import sync_playwright

from hm_fakes import settle, wait_for_home, wait_until

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []

# check_for_update answers from window.__update: an object, null, or the
# string "reject". Every invoke is recorded.
TAURI_STUB = """
window.__docClicks = 0;
const __add = Document.prototype.addEventListener;
Document.prototype.addEventListener = function (type, ...rest) {
  if (type === "click") window.__docClicks++;
  return __add.call(this, type, ...rest);
};
window.__invokes = [];
window.__update = %s;
window.__TAURI_INTERNALS__ = {
  invoke: (cmd, args) => {
    window.__invokes.push({cmd, args});
    if (cmd === "check_for_update") {
      return window.__update === "reject" ? Promise.reject("offline") : Promise.resolve(window.__update);
    }
    return Promise.resolve(cmd === "app_get_version" ? "0.3.0" : null);
  },
};
"""


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def open_app(browser, update="null", tmdb_ok=True, drive_reconnect=False, clock=False):
    """Load Home with fakes. Returns (page, gets, warnings); gets lists every
    GET path (with its query string) in order."""
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    gets, warnings, errors, puts = [], [], [], []
    settings = {"playback_mode": "exclusive", "play_button": "top", "play_fallback": "list",
                "audio_lang": "en", "sub_lang": "en", "prefer_original_audio": True, "hdr_auto_switch": True,
                "languages": [{"code": "en", "name": "English"}, {"code": "es", "name": "Spanish"},
                              {"code": "ja", "name": "Japanese"}]}
    page.on("console", lambda m: warnings.append(m.text) if m.type == "warning" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script(TAURI_STUB % update)
    if clock:
        page.clock.install()

    def route(r):
        full = r.request.url.split("8790", 1)[1]
        path = full.split("?")[0]
        if r.request.method == "GET":
            gets.append(full)
        if path == "/tmdb/status":
            return r.fulfill(json={"configured": True}) if tmdb_ok else r.fulfill(status=500, body="")
        if path == "/sources/status":
            return r.fulfill(json={"configured": True})
        if path == "/trakt/status":
            return r.fulfill(json={"authenticated": True})
        if path == "/drive/status":
            return r.fulfill(json={"connected": True, "needs_reconnect": drive_reconnect})
        if path == "/settings":
            if r.request.method == "PUT":
                body = r.request.post_data_json
                puts.append(body)
                settings.update(body)
            return r.fulfill(json=settings)
        if path == "/config":
            body = {"download_dir": "C:\\HM\\downloads", "poster_dir": "C:\\HM\\posters",
                    "log_dir": "C:\\HM\\logs"}
            if "sizes=false" not in full:
                body.update(cache_bytes=2048, download_bytes=5 * 1024 ** 3)
            return r.fulfill(json=body)
        if path in ("/tmdb/popular", "/tmdb/latest"):
            return r.fulfill(json={"movie": [], "tv": []})
        if path in ("/watch", "/library"):
            return r.fulfill(json={"items": []})
        return r.fulfill(json={})

    page.route("http://127.0.0.1:8790/**", route)
    page.goto(FRONTEND)
    wait_for_home(page)
    page._errors = errors
    page._puts = puts
    return page, gets, warnings


def wait_puts(page, *want):
    """Wait until the last settings saved are these, and the page has shown it."""
    wait_until(page, lambda: page._puts[-len(want):] == list(want))
    settle(page)


def wait_update_check(page):
    """Home is drawn before the update check answers."""
    page.wait_for_function("window.__invokes.some(i => i.cmd === 'check_for_update')")
    settle(page)


def active_cat(page):
    return page.evaluate("document.querySelector('.set-cat.active')?.dataset.cat")


def focused(page):
    return page.evaluate("""() => { const a = document.activeElement;
      return a ? (a.dataset.cat ? 'cat:' + a.dataset.cat : (a.id || a.textContent.trim())) : null; }""")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # --- Categories, lazy loading, keyboard ---------------------------
        page, gets, _ = open_app(browser)
        page.keyboard.press("s")
        page.wait_for_selector(".settings .set-rail")
        settle(page)
        cats = page.eval_on_selector_all(".set-cat", "els => els.map(e => e.dataset.cat)")
        check("five categories", cats == ["playback", "language", "accounts", "storage", "about"], cats)
        check("opens on Playback", active_cat(page) == "playback", active_cat(page))
        check("focus on the rail", focused(page) == "cat:playback", focused(page))
        check("Playback shows its sections", page.locator("#playback-panel .mode-list .btn").count() == 2
              and page.locator("#playbutton-panel .btn").count() == 4
              and page.locator("#playnext-panel .btn").count() == 2
              and page.locator("#hdr-panel .btn").count() == 4)
        check("Playback doesn't walk /config", not any(g.startswith("/config") for g in gets),
              [g for g in gets if g.startswith("/config")])
        check("Playback doesn't load the account panels",
              not any(g.startswith(("/sync/status", "/trakt/device")) for g in gets))

        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        page.wait_for_selector("#downloads-panel button")
        page.wait_for_selector("#cache-panel button")
        check("Down x3 switches to Storage", active_cat(page) == "storage", active_cat(page))
        check("focus stays on the rail", focused(page) == "cat:storage", focused(page))
        cfg = [g for g in gets if g.startswith("/config")]
        check("Storage reads /config once", cfg == ["/config"], cfg)
        txt = page.inner_text("#downloads-panel")
        check("downloads folder + space used", "5.0 GB" in txt and "C:\\HM\\downloads" in txt, txt)
        check("history remembers the category",
              page.evaluate("history.state.params.cat") == "storage")

        page.keyboard.press("ArrowRight")
        check("Right enters the pane", focused(page) == "dl-open", focused(page))
        page.keyboard.press("ArrowRight")
        check("Right goes to the next card", focused(page) == "cache-clear", focused(page))
        page.keyboard.press("ArrowRight")
        check("Right on the last card stays", focused(page) == "cache-clear", focused(page))
        page.keyboard.press("ArrowDown")
        check("Down with nothing below stays", focused(page) == "cache-clear", focused(page))
        page.keyboard.press("ArrowLeft")
        check("Left goes to the previous card", focused(page) == "dl-open", focused(page))
        page.keyboard.press("Enter")
        opened = page.evaluate("window.__invokes.filter(i => i.cmd === 'open_url').map(i => i.args.url)")
        check("Enter opens the downloads folder", opened == ["C:\\HM\\downloads"], opened)
        page.keyboard.press("ArrowLeft")
        check("Left from the first card returns to the rail", focused(page) == "cat:storage", focused(page))
        page.keyboard.press("ArrowRight")
        page.keyboard.press("Backspace")
        check("Backspace in the pane returns to the rail", focused(page) == "cat:storage", focused(page))

        page.keyboard.press("ArrowDown")
        page.wait_for_selector("#logs-panel button")
        cfg = [g for g in gets if g.startswith("/config")]
        check("About reads /config without sizes", cfg[-1] == "/config?sizes=false", cfg)
        check("logs folder shown", "C:\\HM\\logs" in page.inner_text("#logs-panel"))
        check("version shown", "0.3.0" in page.inner_text("#updates-panel"))

        # Accounts: typing in a field stays in the field.
        page.keyboard.press("ArrowUp")
        page.keyboard.press("ArrowUp")
        settle(page)  # all four cards are filled in
        check("Up x2 to Accounts", active_cat(page) == "accounts", active_cat(page))
        titles = page.eval_on_selector_all(".set-pane h2", "els => els.map(e => e.textContent)")
        check("Accounts sections", titles == ["Torbox", "TMDB", "Google Drive", "Trakt"], titles)
        # Cards in a grid: Down past a card's last control goes to the card below.
        below = page.evaluate("""() => {
          const cards = settingsCards();
          const r0 = cards[0].getBoundingClientRect();
          const under = cards.find(c => c !== cards[0] && c.getBoundingClientRect().top > r0.bottom - 1
                                   && c.getBoundingClientRect().left < r0.right);
          const ctl = settingsCardControls(cards[0]);
          ctl[ctl.length - 1].focus();
          return under ? under.id : null;
        }""")
        page.keyboard.press("ArrowDown")
        where = page.evaluate("document.activeElement.closest('section')?.id")
        check("Down past a card goes to the card below", below and where == below, (below, where))
        page.keyboard.press("ArrowUp")
        where = page.evaluate("document.activeElement.closest('section')?.id")
        check("Up past a card goes to the card above", where == "torbox-panel", where)
        page.keyboard.press("Backspace")
        check("Backspace from a card goes to the rail", focused(page) == "cat:accounts", focused(page))

        page.keyboard.press("Backspace")
        gone = lambda: page.locator(".settings").count() == 0
        wait_until(page, gone)
        check("Backspace on the rail goes back", gone())
        page.keyboard.press("s")
        page.wait_for_selector(".settings .set-rail")
        check("reopens the last category", active_cat(page) == "accounts", active_cat(page))

        # A key with focus outside Settings comes back to the rail.
        page.evaluate("document.activeElement.blur()")
        page.keyboard.press("ArrowDown")
        check("arrow with no focus returns to the rail", focused(page) == "cat:accounts", focused(page))
        check("no page errors", not page._errors, page._errors)
        page.close()

        # --- Text fields keep their keys ------------------------------------
        page, gets, _ = open_app(browser)
        page.evaluate("navPush('settings', {cat: 'playback'})")
        page.wait_for_selector("#playback-panel .mode-list")
        page.evaluate("""() => {
          const s = document.querySelector('#playback-panel');
          const i = document.createElement('input'); i.id = 'probe'; s.appendChild(i);
        }""")
        page.wait_for_selector("#probe")
        page.focus("#probe")
        page.keyboard.type("ss")
        page.keyboard.press("Backspace")
        page.keyboard.press("ArrowLeft")
        check("typing s stays in the field", page.input_value("#probe") == "s"
              and page.locator(".settings").count() == 1, page.input_value("#probe"))
        check("Left edits, focus stays in the field", focused(page) == "probe", focused(page))
        page.keyboard.press("Escape")
        check("Escape leaves the field for the rail", focused(page) == "cat:playback", focused(page))
        page.close()

        # --- Play button and Language panels --------------------------------
        page, gets, _ = open_app(browser)
        page.evaluate("navPush('settings', {cat: 'playback'})")
        page.wait_for_selector("#playbutton-panel .btn")
        labels = page.eval_on_selector_all("#playbutton-panel .btn:not(.btn-ghost)", "els => els.map(e => e.textContent)")
        check("Play button defaults: top source, open the list",
              labels == ["Play the top source", "Open the source list"], labels)
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowDown")
        check("Down reaches the second choice", focused(page) == "Always show the source list", focused(page))
        page.keyboard.press("Enter")
        wait_puts(page, {"play_button": "list"})
        check("Always show the list saves play_button=list", page._puts[-1:] == [{"play_button": "list"}], page._puts)
        check("If it fails is hidden for the list",
              not page.locator("#playbutton-panel .set-sub").is_visible())
        page.keyboard.press("ArrowDown")
        check("Down skips the hidden choices, to the card below (Next episode)",
              focused(page) == "Play it automatically", focused(page))
        page.keyboard.press("ArrowUp")
        check("Up comes back", focused(page) == "Always show the source list", focused(page))
        page.keyboard.press("ArrowRight")
        check("Right goes to the Fullscreen mode card",
              focused(page) == "Exclusive fullscreen", focused(page))
        page.keyboard.press("ArrowLeft")
        check("Left comes back to the Play button card",
              focused(page) == "Play the top source", focused(page))
        page.keyboard.press("Enter")
        wait_puts(page, {"play_button": "top"})
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        check("If it fails shows again for top", focused(page) == "Try the next source (up to 3)", focused(page))
        page.keyboard.press("Enter")
        wait_puts(page, {"play_fallback": "next"})
        check("fallback saves play_fallback=next",
              page._puts[-2:] == [{"play_button": "top"}, {"play_fallback": "next"}], page._puts)
        hdr_on = page.eval_on_selector_all("#hdr-panel > :not(.set-sub) .btn:not(.btn-ghost)",
                                           "els => els.map(e => e.textContent)")
        check("HDR switching defaults to on", hdr_on == ["Switch to HDR for HDR videos"], hdr_on)
        page.click("#hdr-panel .btn:has-text('Leave the display')")
        wait_puts(page, {"hdr_auto_switch": ""})
        check("HDR off saves hdr_auto_switch=''", page._puts[-1:] == [{"hdr_auto_switch": ""}], page._puts)
        page.click("#playnext-panel .btn:has-text('Only show a button')")
        wait_puts(page, {"auto_play_next": ""})
        check("Next episode: button only saves auto_play_next=''",
              page._puts[-1:] == [{"auto_play_next": ""}], page._puts)
        # On an SDR screen (v0.4.3, low spec HDR): Best quality by default,
        # reachable with the keys, Low spec saves hdr_sdr_mode.
        sdr_on = page.eval_on_selector_all("#hdr-panel .set-sub .btn:not(.btn-ghost)",
                                           "els => els.map(e => e.textContent)")
        check("SDR screen defaults to Best quality", sdr_on == ["Best quality"], sdr_on)
        controls = page.evaluate("settingsPaneControls().map(e => e.textContent)")
        check("Low spec is in the key order after the HDR choice",
              "Low spec" in controls
              and controls.index("Low spec") > controls.index("Leave the display as it is"), controls)
        page.click("#hdr-panel .btn:has-text('Low spec')")
        wait_puts(page, {"hdr_sdr_mode": "low_spec"})
        check("Low spec saves hdr_sdr_mode=low_spec",
              page._puts[-1:] == [{"hdr_sdr_mode": "low_spec"}], page._puts)
        sdr_on = page.eval_on_selector_all("#hdr-panel .set-sub .btn:not(.btn-ghost)",
                                           "els => els.map(e => e.textContent)")
        check("Low spec shows as chosen", sdr_on == ["Low spec"], sdr_on)

        page.keyboard.press("Escape")
        page.keyboard.press("ArrowDown")
        page.wait_for_selector("#lang-audio")
        check("Language category", active_cat(page) == "language", active_cat(page))
        controls = page.evaluate("settingsPaneControls().map(e => e.id || e.textContent)")
        check("Language: two lists and the original-audio choice",
              controls[:2] == ["lang-audio", "lang-sub"] and len(controls) == 4, controls)
        page.keyboard.press("ArrowRight")
        check("Right enters at Audio language", focused(page) == "lang-audio", focused(page))
        check("the list looks like the season selector",
              page.evaluate("document.querySelector('#lang-audio').classList.contains('season-btn')"))
        page.keyboard.press("ArrowDown")
        settle(page)
        check("Down moves on, it doesn't change the language",
              focused(page) == "lang-sub" and not page._puts[-1:] == [{"audio_lang": "es"}], focused(page))
        page.keyboard.press("ArrowUp")
        check("Up steps back one control", focused(page) == "lang-audio", focused(page))
        page.keyboard.press("ArrowRight")
        check("Right with no other card stays", focused(page) == "lang-audio", focused(page))
        page.keyboard.press("Enter")
        check("Enter opens the list", page.evaluate(
            "document.querySelector('#lang-audio + .season-list').classList.contains('open')"))
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        wait_puts(page, {"audio_lang": "es"})
        check("Down + Enter picks the next language", page._puts[-1:] == [{"audio_lang": "es"}], page._puts)
        check("the button shows it, focus back on it",
              page.inner_text("#lang-audio") == "Spanish" and focused(page) == "lang-audio",
              (page.inner_text("#lang-audio"), focused(page)))
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Escape")
        settle(page)
        check("Escape closes without saving", page._puts[-1:] == [{"audio_lang": "es"}]
              and focused(page) == "lang-sub", page._puts)
        page.keyboard.press("Enter")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        wait_puts(page, {"sub_lang": "ja"})
        check("Subtitle language saves", page._puts[-1:] == [{"sub_lang": "ja"}], page._puts)
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        wait_puts(page, {"prefer_original_audio": ""})
        check("Original audio Off saves ''", page._puts[-1:] == [{"prefer_original_audio": ""}], page._puts)
        page.keyboard.press("ArrowLeft")
        check("Left from the only card reaches the rail", focused(page) == "cat:language", focused(page))
        # Review 2026-12-08 §3: each Language visit used to add two document
        # click listeners that were never removed.
        before = page.evaluate("window.__docClicks")
        for _ in range(3):
            page.keyboard.press("ArrowUp")
            page.keyboard.press("ArrowDown")
            page.wait_for_selector("#lang-audio")
        after = page.evaluate("window.__docClicks")
        check("revisiting Language adds no document listeners", after == before, (before, after))
        page.click("#lang-audio")
        opened = page.evaluate("document.querySelector('#lang-audio + .season-list').classList.contains('open')")
        page.mouse.click(5, 5)
        closed = page.evaluate("""() => {
            const l = document.querySelector('#lang-audio + .season-list');
            return !l.classList.contains('open')
                && document.querySelector('#lang-audio').getAttribute('aria-expanded') === 'false';
        }""")
        check("a click elsewhere closes the list", opened and closed, (opened, closed))
        check("no page errors (panels)", not page._errors, page._errors)
        page.close()

        # --- Problem dots -> categories, deep link ---------------------------
        page, gets, _ = open_app(browser, tmdb_ok=False, drive_reconnect=True)
        page.wait_for_selector(".svc-dot")
        page.evaluate("document.querySelector('.svc-fix[data-panel=\"sync-panel\"]').click()")
        page.wait_for_selector("#sync-panel.panel-highlight")
        check("dot's Open Settings lands on Accounts", active_cat(page) == "accounts", active_cat(page))
        settle(page)
        flags = page.eval_on_selector_all(".set-cat.has-flag", "els => els.map(e => e.dataset.cat)")
        check("bad /tmdb/status flags Accounts only", flags == ["accounts"], flags)
        page.close()

        # --- Update bubble -------------------------------------------------
        page, _, _ = open_app(browser, update='{"version": "9.9.9", "notes": ""}')
        page.wait_for_selector(".svc-dot-update")
        tip = page.inner_text(".svc-dot-update .svc-tip")
        check("update bubble names the version", "Home Media 9.9.9 is ready to install" in tip, tip)
        color = page.evaluate("getComputedStyle(document.querySelector('.svc-dot-update')).backgroundColor")
        check("update bubble is amber", color == "rgb(224, 161, 58)", color)
        page.evaluate("navPush('settings', {cat: 'playback'})")
        page.wait_for_selector(".set-rail")
        settle(page)
        flags = page.eval_on_selector_all(".set-cat.has-flag", "els => els.map(e => e.dataset.cat)")
        check("an update flags About", flags == ["about"], flags)
        page.evaluate("document.querySelector('.svc-dot-update .svc-fix').click()")
        page.wait_for_selector("#updates-panel.panel-highlight")
        check("its Open Settings lands on About", active_cat(page) == "about", active_cat(page))
        page.close()

        page, _, _ = open_app(browser, update="null")
        wait_update_check(page)
        check("no update: no bubble", page.locator(".svc-dot-update").count() == 0)
        page.close()

        page, _, warnings = open_app(browser, update='"reject"')
        wait_update_check(page)
        check("failed check: no bubble", page.locator(".svc-dot-update").count() == 0)
        check("failed check: a warning", any("update check failed" in w for w in warnings), warnings)
        page.close()

        page, _, _ = open_app(browser, update="null", clock=True)
        wait_update_check(page)
        n = lambda: page.evaluate("window.__invokes.filter(i => i.cmd === 'check_for_update').length")
        first = n()
        page.evaluate("window.__update = {version: '9.9.10'}")
        # fast_forward runs a timer that came due once, like a PC waking up.
        # run_for ran each: 4,000 polls for the downloads badge, 20 s.
        page.clock.fast_forward(11 * 3600 * 1000)
        settle(page)
        mid = n()
        page.clock.fast_forward(1 * 3600 * 1000 + 5000)
        settle(page)
        check("re-checks after 12 h, not before", (first, mid, n()) == (1, 1, 2), (first, mid, n()))
        check("a later update shows the bubble", page.locator(".svc-dot-update").count() == 1)
        page.close()

        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
