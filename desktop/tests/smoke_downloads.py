"""Headless browser test of the downloads and library UI (seasons, reasons).

What it checks: the Downloads screen's Failed list shows why a download
failed, with one Clear all however often it refreshes; starting a download sends the season along with the episode; the
library title page labels episodes "S1 E3" (and "Episode 4" when the season
is unknown); removing an episode deletes by season and episode.

Fully faked: every backend call is answered in the browser and the Tauri
bridge is a stub, so no backend, DB or keys are needed and nothing is
written anywhere.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_downloads.py

HM_FRONTEND overrides the frontend URL (the test runner serves desktop/src
on a free port). Exit code 0 when every check passes.
"""
import json
import os
import sys

from playwright.sync_api import sync_playwright

from hm_fakes import freeze, settle, wait_for_home, wait_until

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []

TAURI_STUB = """
window.__TAURI_INTERNALS__ = {
  invoke: (cmd) => Promise.resolve(cmd === "app_get_version" ? "0.0.0" : null),
};
window.confirm = () => true;
"""

DOWNLOADS = {"downloads": [
    {"id": 1, "title_id": 7, "type": "tv", "season": 2, "episode": 5,
     "status": "failed", "error": "Disk full", "progress": 0.4,
     "file_path": r"C:\\dl\\Show\\Season 02\\Show S02E05.mkv", "size_bytes": 1000},
]}

LIBRARY = {"titles": [{
    "tmdb_id": 7, "type": "tv", "title": "Show", "year": 2020, "poster": None,
    "overview": "", "file_count": 2, "watch": None,
    "episodes": [
        {"season": 1, "episode": 3, "file_path": r"C:\\dl\\a.mkv",
         "completed": False, "position_ms": 0, "duration_ms": 0},
        {"season": None, "episode": 4, "file_path": r"C:\\dl\\b.mkv",
         "completed": False, "position_ms": 0, "duration_ms": 0},
    ],
}]}


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def new_page(browser, calls, refused=None):
    page = browser.new_page()
    page.add_init_script(TAURI_STUB)

    def route(r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        method = r.request.method
        calls.append((method, path, r.request.post_data))
        if path == "/downloads" and method == "GET":
            return r.fulfill(json=calls_downloads(calls))
        if path == "/downloads" and method == "POST":
            if refused:
                return r.fulfill(status=507, json={"detail": refused})
            return r.fulfill(json={"id": 9})
        if path == "/sources/resolve":
            return r.fulfill(json={"download_url": "https://cdn/x", "file_id": 1,
                                   "files": [{"file_id": 1, "name": "x.mkv", "size": 5}]})
        if path == "/library":
            return r.fulfill(json=LIBRARY)
        if path.startswith("/library/") and method == "DELETE":
            return r.fulfill(json={"removed": 1})
        if path in ("/tmdb/popular", "/tmdb/latest"):
            return r.fulfill(json={"movie": [], "tv": []})
        if path in ("/watch/continue", "/library"):
            return r.fulfill(json={"items": []})
        return r.fulfill(json={})

    page.route("http://127.0.0.1:8790/**", route)
    page.clock.install()
    page.goto(FRONTEND)
    wait_for_home(page)
    return page


def calls_downloads(calls):
    # The download flow's dedupe lookup must see no existing row.
    return DOWNLOADS if any(c[1] == "/__downloads_screen" for c in calls) else {"downloads": []}


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # Failed list shows the reason.
        calls = [("GET", "/__downloads_screen", None)]
        page = new_page(browser, calls)
        page.evaluate("navPush('downloads', {})")
        page.wait_for_selector(".dl-item-failed")
        err = page.text_content(".dl-item-failed .dl-error") or ""
        check("failed list shows the reason", err.strip() == "Disk full", err)
        name = page.text_content(".dl-item-failed .dl-name") or ""
        check("failed row named by its file", name.strip() == "Show S02E05.mkv", name)
        # The list refreshes every 3 s: still one Clear all after two refreshes.
        asked = lambda: sum(1 for c in calls if c[:2] == ("GET", "/downloads"))
        freeze(page)
        settle(page)
        before = asked()
        for _ in range(2):
            page.clock.run_for(3000)
            settle(page)
        refreshes = asked() - before  # the top bar's badge may ask once too
        n_clear = page.locator(".dl-failed-header .dl-clear-all").count()
        check("one Clear all after refreshes", refreshes >= 2 and n_clear == 1, (refreshes, n_clear))
        page.close()

        # Starting a download sends the season.
        calls = []
        page = new_page(browser, calls)
        ok = page.evaluate(
            "pickSourceDownload({id: 7, _type: 'tv', name: 'Show'}, {hash: 'abc'}, 2, 3)")
        posts = [json.loads(c[2]) for c in calls if c[0] == "POST" and c[1] == "/downloads"]
        # pickSourceDownload returns {ok, error, cancelled} (v0.3.0 item 13).
        check("download started", (ok or {}).get("ok") is True and len(posts) == 1, str(ok))
        body = posts[0] if posts else {}
        check("download request sends the season",
              body.get("season") == 2 and body.get("episode") == 3, str(body))
        page.close()

        # One the backend refuses says why, in its words.
        why = "Not enough disk space. This needs 10.0 GB plus 2.0 GB to spare, and 3.0 GB is free."
        page = new_page(browser, [], refused=why)
        res = page.evaluate("""async () => {
          const said = [];
          const r = await pickSourceDownload({id: 7, _type: 'tv', name: 'Show'}, {hash: 'abc'}, 2, 3,
            { step() {}, done() { said.push("done"); }, fail(m) { said.push(m); } });
          return { r, said };
        }""")
        check("a refused download says why", res["said"] == [why]
              and res["r"] == {"ok": False, "error": why}, str(res))
        page.close()

        # Library title page: labels and season-aware removal.
        calls = []
        page = new_page(browser, calls)
        page.evaluate("navPush('librarytitle', {id: 7, type: 'tv'})")
        page.wait_for_selector(".ep-label")
        labels = [t.strip() for t in page.locator(".ep-label").all_text_contents()]
        check("library labels S1 E3", labels[:1] == ["S1 E3"], str(labels))
        check("unknown season labelled Episode 4", labels[1:2] == ["Episode 4"], str(labels))
        page.locator(".ep-trash").first.click()
        wait_until(page, lambda: any(c[0] == "DELETE" for c in calls))
        settle(page)
        dels = [c[1] for c in calls if c[0] == "DELETE"]
        check("remove deletes by season and episode",
              dels == ["/library/7/seasons/1/episodes/3"], str(dels))
        page.close()

        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
