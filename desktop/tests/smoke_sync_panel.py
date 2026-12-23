"""Headless browser test of the Google Drive panel's Sync now (Settings ->
Accounts).

What it checks: after Sync now the panel shows the new "Last sync" and
"pending" (it used to keep the values from when the panel opened, so a sync
that had just run still read "Last sync: <3 days ago>" and "pending: 9"),
the result message survives the re-render, focus stays on Sync now and the
button works again; an error answer is shown the same way; sync times are
shown in local time (the backend stores UTC), "pushed:" only appears when it
differs from the sync time, and an unparseable time is shown as is.

Fully faked: every backend call is answered in the browser and the Tauri
bridge is a stub, so no backend, DB or keys are needed.

  # terminal 1 - the frontend source
  cd desktop/src && python -m http.server 5173 --bind 127.0.0.1
  # terminal 2 (pip install playwright && python -m playwright install chromium)
  python desktop/tests/smoke_sync_panel.py

HM_FRONTEND overrides the frontend URL (run_all.py serves on a free port).
Exit code 0 when every check passes.
"""
import os
import sys

from playwright.sync_api import sync_playwright

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5173/index.html")
results = []

TAURI_STUB = """
window.__TAURI_INTERNALS__ = {
  invoke: (cmd) => Promise.resolve(cmd === "app_get_version" ? "0.4.2" : null),
};
"""


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def sync_row(at, pushed=None, error=None):
    return {"last_sync_at": at, "last_push_at": pushed or at,
            "pending_count": 0, "last_error": error}


def open_accounts(browser, sync_answer, before, after, settings=None):
    """Open Settings -> Accounts with the Drive panel showing *before*
    ({"last_sync", "pending_count"}); POST /sync answers *sync_answer* and
    switches /settings to *after*. Returns (page, state)."""
    # A fixed zone and locale, so the local-time text is known.
    ctx = browser.new_context(viewport={"width": 1400, "height": 900},
                              timezone_id="America/New_York", locale="en-US")
    page = ctx.new_page()
    state = {"sync": dict(before), "posts": 0, "errors": []}
    page.on("pageerror", lambda e: state["errors"].append(str(e)))
    page.add_init_script(TAURI_STUB)

    def route(r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        if path == "/settings":
            return r.fulfill(json={
                "device_id": "marcp", "drive_connected": True, "drive_client_id": "id",
                "storage_backend": "drive", "sync": state["sync"],
                "languages": [{"code": "en", "name": "English"}], **(settings or {}),
            })
        if path == "/drive/status":
            return r.fulfill(json={"connected": True, "needs_reconnect": False})
        if path == "/sync" and r.request.method == "POST":
            state["posts"] += 1
            state["sync"] = dict(after)
            return r.fulfill(json=sync_answer)
        if path in ("/tmdb/status", "/sources/status"):
            return r.fulfill(json={"configured": True})
        if path == "/trakt/status":
            return r.fulfill(json={"authenticated": True})
        if path in ("/tmdb/popular", "/tmdb/latest"):
            return r.fulfill(json={"movie": [], "tv": []})
        if path in ("/watch", "/library"):
            return r.fulfill(json={"items": []})
        return r.fulfill(json={})

    page.route("http://127.0.0.1:8790/**", route)
    page.goto(FRONTEND)
    page.wait_for_selector("#power")
    page.wait_for_function("typeof boot === 'function'")
    page.wait_for_timeout(300)
    page.keyboard.press("s")
    page.wait_for_selector(".settings .set-rail")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    page.wait_for_selector("#sync-now")
    return page, state


def panel(page):
    return page.inner_text("#sync-panel")


def press_sync_now(page):
    page.focus("#sync-now")
    page.keyboard.press("Enter")
    page.wait_for_function(
        "() => { const m = document.getElementById('sync-now-msg');"
        " return m && m.textContent && !m.textContent.startsWith('Syncing'); }")
    page.wait_for_timeout(100)


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # --- The Google client built into releases (v0.4.5) ----------------
        for label, built_in, own_id, fields in (
                ("a fresh install of a release: just Connect Drive", True, None, False),
                ("a build without a client asks for one", False, None, True),
                ("a PC with its own client can still change it", True, "own", True)):
            page, state = open_accounts(
                browser, {}, before={"last_sync": None, "pending_count": 0}, after={},
                settings={"drive_connected": False, "drive_client_id": own_id,
                          "drive_client_built_in": built_in})
            check(label, page.inner_text("#sync-drive-connect") == "Connect Drive"
                  and bool(page.query_selector("#sync-drive-creds")) is fields and not state["errors"],
                  state["errors"])
            page.context.close()

        # --- The reported case: a sync that changes nothing ----------------
        page, state = open_accounts(
            browser, {"pushed": 0, "pulled": 0, "error": None},
            before={"last_sync": sync_row("2026-12-15 09:30:27"), "pending_count": 9},
            after={"last_sync": sync_row("2026-12-19 01:03:02"), "pending_count": 0},
        )
        txt = panel(page)
        check("opens with the stored values", "pending: 9" in txt, txt)
        check("UTC time shown in local time", "Dec 15, 2026, 4:30 AM" in txt
              and "09:30:27" not in txt, txt)
        check("no 'pushed:' when it equals the sync time", "pushed:" not in txt, txt)

        press_sync_now(page)
        txt = panel(page)
        check("one sync request", state["posts"] == 1, state["posts"])
        check("result message shown", "Synced: 0 pushed, 0 pulled" in txt, txt)
        check("pending refreshed", "pending: 0" in txt and "pending: 9" not in txt, txt)
        check("last sync refreshed", "Dec 18, 2026, 8:03 PM" in txt and "Dec 15" not in txt, txt)
        check("focus back on Sync now", page.evaluate("document.activeElement?.id") == "sync-now",
              page.evaluate("document.activeElement?.id"))
        check("Sync now enabled again", page.is_enabled("#sync-now"))
        press_sync_now(page)
        check("a second press syncs again", state["posts"] == 2, state["posts"])
        check("no page errors", not state["errors"], state["errors"])
        page.context.close()

        # --- An error answer, a separate push time, an odd value -----------
        page, state = open_accounts(
            browser, {"pushed": 0, "pulled": 0, "error": "already syncing"},
            before={"last_sync": sync_row("not a time"), "pending_count": 2},
            after={"last_sync": sync_row("2026-12-19 01:03:02", pushed="2026-12-19 01:10:00",
                                         error="push tv:1399: ReadTimeout"),
                   "pending_count": 1},
        )
        check("unparseable time shown as is", "Last sync: not a time" in panel(page), panel(page))
        press_sync_now(page)
        txt = panel(page)
        check("error message shown", "already syncing" in txt, txt)
        check("panel refreshed after an error", "pending: 1" in txt, txt)
        check("differing push time shown", "pushed: Dec 18, 2026, 8:10 PM" in txt, txt)
        check("stored error shown", "error: push tv:1399: ReadTimeout" in txt, txt)
        check("no page errors (error case)", not state["errors"], state["errors"])
        page.context.close()

        browser.close()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
