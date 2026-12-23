"""Headless browser test of the air dates on episode cards (v0.3.0 item 5).

What it checks: an aired episode's card shows its date ("May 8, 2001"), a
future one shows "Airs Jun 3, 2099", an episode airing today counts as aired,
and a missing date shows nothing. Runs in time zones west and east of UTC
(America/New_York, America/Los_Angeles, Pacific/Kiritimati) to catch a
date-only "YYYY-MM-DD" being read as UTC midnight (May 7 west of UTC).

Fully faked: every backend call is answered in the browser and the Tauri
bridge is a stub, so no backend, DB or keys are needed.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_airdates.py

HM_FRONTEND overrides the frontend URL (the test runner serves on a free
port). Takes a few seconds. Exit code 0 when every check passes.
"""
import os
import sys
from datetime import date, timedelta

from playwright.sync_api import sync_playwright

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []

TAURI_STUB = """
window.__TAURI_INTERNALS__ = {
  invoke: (cmd) => Promise.resolve(cmd === "app_get_version" ? "0.0.0" : null),
};
"""

SHOW = {"id": 500, "_type": "tv", "name": "Airing Show",
        "seasons": [{"season_number": 1, "episode_count": 6}]}


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def season_payload(today):
    """Episodes 1-6. 'Today'/'tomorrow' are in the page's own time zone."""
    return {"episodes": [
        {"episode_number": 1, "name": "Pilot", "air_date": "2001-05-08",
         "overview": "First one."},
        {"episode_number": 2, "name": "Future", "air_date": "2099-06-03"},
        {"episode_number": 3, "name": "Undated", "air_date": None},
        {"episode_number": 4, "name": "Today", "air_date": today.isoformat()},
        {"episode_number": 5, "name": "Tomorrow",
         "air_date": (today + timedelta(days=1)).isoformat()},
        {"episode_number": 6, "name": "No key"},
    ]}, today


def open_show(browser, tz):
    ctx = browser.new_context(timezone_id=tz)
    page = ctx.new_page()
    # "Today" as the page sees it in this time zone. Asked of the browser,
    # not Python: Windows' Python has no time-zone database (no tzdata).
    y, m, d = page.evaluate("(() => { const t = new Date(); "
                            "return [t.getFullYear(), t.getMonth() + 1, t.getDate()]; })()")
    page.add_init_script(TAURI_STUB)
    season, today = season_payload(date(y, m, d))

    def route(r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        if path == "/tmdb/season/500/1":
            return r.fulfill(json=season)
        if path in ("/tmdb/popular", "/tmdb/latest"):
            return r.fulfill(json={"movie": [], "tv": []})
        if path in ("/watch/continue", "/library"):
            return r.fulfill(json={"items": []})
        if path.startswith("/tmdb/image"):
            return r.fulfill(status=404, body="")
        return r.fulfill(json={})

    page.route("http://127.0.0.1:8790/**", route)
    page.goto(FRONTEND)
    page.wait_for_selector("#power")
    # #power is in index.html; main.js (the last file) may not have run yet (a loaded PC).
    page.wait_for_function("typeof boot === 'function'")
    page.evaluate("""(show) => {
      cacheSet(detailKey(show.id, "tv"), show);
      navPush("detail", { id: show.id, type: "tv", season: 1, episode: 1 });
    }""", SHOW)
    page.wait_for_selector(".ep-card .ep-name")
    return ctx, page, today


def card_dates(page):
    """{episode number: ep-date text or None}, plus each card's child order."""
    return page.evaluate("""() => [...document.querySelectorAll(".ep-card")].map(c => {
      const d = c.querySelector(".ep-date");
      return { ep: Number(c.dataset.ep), date: d ? d.textContent : null,
               order: [...c.querySelector(".ep-body").children].map(n => n.className) };
    })""")


def fmt(d):
    return d.strftime("%b ") + str(d.day) + d.strftime(", %Y")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for tz in ("America/New_York", "America/Los_Angeles", "Pacific/Kiritimati"):
            ctx, page, today = open_show(browser, tz)
            cards = {c["ep"]: c for c in card_dates(page)}
            got = {k: v["date"] for k, v in cards.items()}
            page_tz = page.evaluate("() => Intl.DateTimeFormat().resolvedOptions().timeZone")
            check(f"{tz}: page runs in that time zone", page_tz == tz, page_tz)
            check(f"{tz}: aired date, no UTC off-by-one", got.get(1) == "May 8, 2001", str(got.get(1)))
            check(f"{tz}: future date says Airs", got.get(2) == "Airs Jun 3, 2099", str(got.get(2)))
            check(f"{tz}: null date shows nothing", got.get(3) is None, str(got.get(3)))
            check(f"{tz}: missing key shows nothing", got.get(6) is None, str(got.get(6)))
            check(f"{tz}: airing today counts as aired", got.get(4) == fmt(today), str(got.get(4)))
            tomorrow = today + timedelta(days=1)
            check(f"{tz}: tomorrow says Airs", got.get(5) == "Airs " + fmt(tomorrow), str(got.get(5)))
            check(f"{tz}: date sits between name and overview",
                  cards[1]["order"] == ["ep-name", "ep-date", "ep-overview"], str(cards[1]["order"]))
            ctx.close()

        # Styling: muted, small, one line.
        ctx, page, _ = open_show(browser, "America/New_York")
        style = page.evaluate("""() => {
          const s = getComputedStyle(document.querySelector(".ep-card .ep-date"));
          return { size: s.fontSize, ws: s.whiteSpace };
        }""")
        check("style: ~12px on one line", style == {"size": "12px", "ws": "nowrap"}, str(style))
        ctx.close()
        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
