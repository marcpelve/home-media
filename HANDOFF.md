# Project Handoff: home-media

**Date:** 2026-12-10
**Branch:** `main` @ `31295fb`, tagged and released as **v0.4.2** (plus the
docs PR that adds this file)
**Pick up here:** "Next steps" below. v0.4.1 (the review fixes) and
v0.4.2 (the Anime tab, narrower Drive access) are both released.

## Where things stand
- **v0.4.2 is released** by CI (workflow green):
  - The release is published, not a draft.
  - `latest.json` says 0.4.2, has the signature and points at
    `Home.Media_0.4.2_x64-setup.exe`. The link downloads.
  - The `.nsis.zip` and both `.sig` files are present.
  - The tag points at main's merge commit (`31295fb`).
- **v0.4.1** (2026-12-09, tag on `e8728c7`) came before it, with the same
  checks passed.
- **Dev PC:** both releases were tested on branch builds before their PRs.
  Drive was reconnected with the new, narrower access, and sync works.
- **HTPC:** on an earlier version. The in-app updater offers 0.4.2. Its
  Drive sign-in was cancelled when the app's access was removed in the
  Google account (2026-12-10), so after updating it needs one
  **Reconnect Drive** (Settings -> Accounts).
- **Google sign-in:** the OAuth app is published ("In production"), with
  no verification needed. Its home page, privacy policy and terms are on
  GitHub Pages (below).
- **GitHub:** `main` and `gh-pages` (the website; keep it), plus this docs
  branch until it merges.

## What changed (and why)
STATE.md has one entry per step. PLAN.md S19 has the as-built notes.

### v0.4.1: the review fixes (PRs #35, #36)
Review 2026-12-09 (`docs/review-2026-12-09-v0.4.0.md`):
- **§1, a cancelled download came back:** a season job's retry pass now
  leaves alone any episode whose download you cancelled or removed
  (`season_downloads.py`, `DownloadManager.row_state`).
- **§2, lookups found nothing while downloads ran:** downloads pause while
  a source lookup runs, for at most 15 s in total
  (`DownloadManager.paused_for_lookup`, used by `routers/sources.py`).
  The streams stay open; the chunk loop just waits.
- **§3:** a season heading that only repeats the show's name isn't shown
  (`seasonSubtitle` in `detail.js`).
- **§5:** Cocoscrapers' SyntaxWarnings are ignored, so they no longer show
  as ERROR lines in backend.log.
- **§4** (an HTTP 400 for a just-added torrent) is still open: its body is
  logged now, and it hasn't happened again.
- Also: browser tests wait for main.js to load, not just the page (a
  race seen in a build log), and `display.py`'s docstring no longer
  warns in PyInstaller.

### v0.4.2: the Anime tab (PR #37)
- **The ask:** keep anime out of TV when you don't want it, and see only
  anime when you do.
- **Tabs:** All / Movies / TV / Anime on Home, Search and Library, with
  All / Shows / Movies under Anime. Each screen remembers its tab
  (localStorage `hm.tabs.home`, `.search`, `.library`).
- **What counts as anime:** Animation (TMDB genre 16) and Japanese
  (original language `ja`, or origin country JP), as `seasons.is_anime`
  already decided. Solo Leveling counts (its TMDB language is `ja`).
- **Home's Anime tab** has its own rows from `GET /tmdb/anime`: airing
  now, then popular, new and top rated, each for shows and movies.
- Library and Continue Watching items carry `anime`, from the cached TMDB
  details (any age), so no new fetches.
- Design and decisions: `docs/plan-v0.4.2.md`.

### v0.4.2: Google sign-in published, Drive access narrowed (PR #38)
- **Why:** an OAuth app left in Testing loses its sign-ins every 7 days.
  Publishing needed a home page, privacy policy and terms on an
  authorized domain, so those went up on GitHub Pages
  (`https://marcpelve.github.io/home-media/`, branch `gh-pages`, no
  contact email by the user's choice).
- **Then:** Google asked for verification because the app asked for full
  Drive access (a restricted scope). The app now asks only for
  `drive.file`: it sees only the files it created, which is everything it
  syncs. That scope needs no verification.
- **Google Cloud Console:** Data Access lists only `drive.file`. The
  Branding page has the three Pages links and `marcpelve.github.io` as
  the authorized domain. The OAuth client is unchanged, and must stay
  so: `drive.file` access belongs to the client, and a new client
  couldn't see the existing HomeMedia folder.
- **Reconnecting** reuses the saved HomeMedia folder when the sign-in can
  see it, and logs `drive: using the HomeMedia folder (<id>)`. If it
  can't, it creates a new folder and logs a warning with both ids.
- **Drive reads** now wait 15 s (httpx's default was 5 s) and retry once
  after a timeout. A sync on 2026-12-10 had lost 4 titles to the 5 s
  limit. Writes aren't retried: a create that timed out may have landed.

## Decisions for the next releases
- **0.5.0, play next and skip intro:**
  - A bundled mpv Lua script draws the buttons on mpv's window and talks
    to the backend over the IPC pipe. The bundled mpv has Lua.
  - Auto-play is on by default, with a 10 s countdown in the credits and
    "Still watching?" after 2 episodes in a row.
  - The Next button shows at the credits chapter, or at 90%. The next
    episode is prefetched at 85%.
  - Pressing Next marks the episode watched.
  - HDR stays on only when the next file is HDR too (review 2026-12-08 §2).
  - Skip intro shows only when the times are known: from chapters, or
    AniSkip for anime (to be probed).
- **0.6.0, refactor and workflow:** tests in GitHub Actions, main.js split
  by area, and other cleanups.
- **Not planned:** more anime sources; preferring the same release group;
  season-pack downloads.

## How work is done
1. Runtime experiments first where possible: mpv's console, Win+Alt+B for
   HDR, `scripts/hdr_check.py`.
2. Push a branch, with no PR yet. The user builds it with
   `C:\ai\repos\home-media\scripts\build-test.bat <branch>`.
   - Always run it from the main checkout.
   - It skips the unchanged backend and browser test steps; `set FORCE=1`
     runs all of them.
   - The test worktree has no venv: use
     `C:\ai\repos\home-media\backend\.venv\Scripts\python`.
3. Batch several changes per build: rebuilds are slow. Open the PR only
   after the user confirms. Docs-only and version-bump PRs can go up
   straight away.
4. Commits are under Marc Pelve, with no AI lines. Open PRs through the
   REST API (`gh api .../pulls`); the user deletes the "Generated by Claude
   Code" footer. The user merges, pushes tags and runs `.bat` files.
5. After each test run, read `%LOCALAPPDATA%\HomeMedia\logs\backend.log`
   through the connected folder. It found the Drive timeouts this time.
6. For anything about TMDB's anime data, use real data: the survey output
   (`%LOCALAPPDATA%\HomeMedia\logs\anime_survey.json` on the dev PC) or
   real TMDB responses, never invented fixtures.
7. Independent pieces of work can run in parallel (separate worktrees or
   agents), within reason.

## Next steps
1. **The user:**
   - Run `scripts\sync-main.bat` (parity with main, rebuild).
   - Update the HTPC to 0.4.2, then Reconnect Drive there.
2. **0.4.x:** `docs/review-2026-12-10-v0.4.2.md`, in its "Suggested
   order".
3. **0.5.0** (above): start with a spike, a tiny Lua script that draws a
   button and sends a script-message, in both fullscreen modes.
4. **Still open from before:**
   - Review 2026-12-09 §4: when the HTTP 400 shows up in backend.log,
     read its body.
   - Bump CI's pinned mpv when shinchiro prunes the build.
   - The older reviews' remaining items.

## Gotchas learned
- **Don't change the Google OAuth client.** `drive.file` only sees files
  that client created. A new client means a new HomeMedia folder and an
  empty first sync.
- **Don't widen the Drive scope again:** full Drive access is a restricted
  scope and brings back Google's verification.
- **Removing the app's access in the Google account** cancels the sign-in
  on every PC, not just one.
- **Drive can take more than 5 s** to send a small file. Reads now allow
  15 s and retry once; an unread title still isn't pushed that round.
- **Publishing the OAuth app** needs the Branding links on an authorized
  domain; the Publish button stays grey until they match.
- **A static element doesn't mean main.js loaded:** browser tests wait for
  `navPush` after `#power`.
- Still true:
  - build-test.bat runs from the main checkout;
  - fixed waits in browser tests miss on a loaded PC (`run_all.py`
    reruns a failed test alone);
  - TorBox can answer HTTP 400 for a moment on a just-added torrent;
  - nyaa ignores bare numbers in a query;
  - mpv's `display-names` is stale while paused;
  - `pool.map` stops at the first exception;
  - tests run on Windows too; `window.__TAURI__` doesn't exist; WebView2
    ignores `window.close()`; Torbox `mylist` is server-cached; sync never
    deletes; whole-doc pushes overwrite; `desktop.exe` reuses anything on
    127.0.0.1:8790.

## References
- **Data and DB (installed app):** `%LOCALAPPDATA%\HomeMedia\`. The
  settings table holds the credentials; never print or commit them.
- **Logs:** `%LOCALAPPDATA%\HomeMedia\logs\{shell,backend}.log`. New since
  0.4.0:
  - `drive: using the HomeMedia folder (<id>)` (or the warning when a new
    one was created);
  - downloads pause during a lookup (no log line; at most 15 s).
- **Website:** `gh-pages` branch, served at
  `https://marcpelve.github.io/home-media/` (`index.html`,
  `privacy.html`, `terms.html`). The privacy policy describes what the
  app does with Drive data; update it if that changes.
- **Scripts:** `scripts\build-test.bat`, `scripts\sync-main.bat`,
  `scripts\anime_survey.py`, `scripts\anime_source_probe.py`,
  `scripts\scrape_timing.py`, `scripts\measure.ps1`,
  `scripts\measure_home.py`, `scripts\hdr_check.py`.
- **Browser tests:** `desktop/tests/smoke_*.py` (14), all faked;
  `run_all.py` runs them. Backend: 592 tests.
- **Plan and results:** PLAN.md S19, `docs/plan-v0.4.2.md`.
- **Backlog:** `docs/review-2026-12-10-v0.4.2.md` first, then the older
  `docs/review-*.md`.
