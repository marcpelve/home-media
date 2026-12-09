# Project Handoff: home-media

**Date:** 2026-12-09
**Branch:** `main` @ `2d66426`, tagged and released as **v0.4.0** (plus the
docs PR that adds this file)
**Pick up here:** "Next steps" below. v0.4.0 is done: anime seasons and
sources, Download season, and the round-3 improvements.

## Where things stand
- **v0.4.0 is released** by CI (workflow green):
  - The release is published, not a draft.
  - `latest.json` says 0.4.0, has the signature and points at
    `Home.Media_0.4.0_x64-setup.exe`. The link downloads.
  - The `.nsis.zip` and both `.sig` files are present.
  - The tag points at main's merge commit (`2d66426`).
- **v0.3.1** (2026-12-08, PRs #25-#26) came before it: a faster launch and
  a progress bar on every poster card.
- **How 0.4.0 shipped:** three rounds, each built and tested by the user
  on the dev PC before its PR:
  - round 1, PR #29: anime seasons;
  - round 2, PR #30: anime sources and faster lists;
  - round 3, PR #31: improvements the user picked;
  - PR #32: a sync fix found in the logs;
  - PR #33: the release bump.
- **Dev PC:** every round was tested on branch builds. The sync fix (#32)
  hasn't been checked there yet (see "Next steps").
- **HTPC:** still on an earlier version. The in-app updater offers 0.4.0.
- **GitHub:** only `main` (plus this docs branch until it merges).

## What changed in v0.4.0 (and why)
The design and the round-by-round record are in `docs/plan-v0.4.0.md`.
STATE.md has one entry per round. PLAN.md S18 has the as-built notes.

### Round 1: anime seasons (PR #29)
- **The problem:** TMDB keeps many anime as one long season (Blue Box
  S1E26 is really Season 2 E1), so episodes landed in the wrong season
  everywhere.
- **The survey:** `scripts/anime_survey.py` (330 shows) showed TMDB's own
  seasons are right for most. Of the 29 lumped shows, the 22 modern ones
  have a "Seasons" episode group with the real split.
- **The design** (`app/seasons.py`):
  - A show with such a group gets a layout. It's display only: storage,
    sync, dedupe and delete stay in TMDB numbering.
  - The page and every label show the real numbers.
  - The layout choice (Season layout on the page) syncs from the start
    (`season_layout` in the title doc).
  - Downloads are named by the real numbers (`display_season` /
    `display_episode` columns).
- **Also:**
  - The detail page moved into `desktop/src/detail.js`.
  - Review 2026-12-08 §6: quitting waits less than the frontend.
  - Review §9: the sync loop logs failed titles.

### Round 2: anime sources (PR #30)
- **nyaa** (`app/anime_sources.py`) runs next to Cocoscrapers for anime,
  searched by the real season and absolute number. Two OR queries are
  made per episode, and every result's name is parsed.
  - The probe (`scripts/anime_source_probe.py`) found nyaa answers in every
    naming style.
  - TorBox's Search API and AnimeTosho don't resolve on the dev PC's
    network.
- **Packs:** `torbox.pick_file` matches every numbering. An anime pack
  without the episode plays nothing rather than the wrong episode.
- **Tags and ranking:** Dual Audio, Dub, Season Pack, EN Subs and No EN
  Subs; ranking follows the Language settings.
- **Faster lists for every title:**
  - `scripts/scrape_timing.py` showed bitcq took 7 s for nothing.
  - bitcq, mediafusion and Cocoscrapers' own nyaa (all categories,
    French included) are off.
  - There's a 5 s scrape limit, and one batched TorBox cached check.
  - Lists that took 8 s (shows) and 15-20 s (anime) now feel quick.
- **Two fixes from testing:**
  - HDR switches the monitor the app is on: mpv still named DISPLAY1 while
    paused.
  - Full subtitles are picked over "Signs & Songs".

### Round 3 (PR #31)
- **Rewatching:** something already watched goes back to in progress
  after 2 minutes.
- **Library cards** show progress.
- **Download season** (`app/season_downloads.py`, `POST /downloads/season`):
  - It downloads the top source of each aired episode, two at a time, with
    up to 3 sources per episode.
  - It skips what you already have. Once its downloads finish, it tries
    anything missing once more.
  - The first real run (The Apothecary Diaries S3) showed why the retry
    pass is needed:
    - an HTTP 400 on a just-added torrent;
    - a lookup that timed out while two downloads used the bandwidth.
- **Detail page:**
  - Download and Watched are button groups that open their choices beside
    them.
  - The Mark episode button is gone: it acted on whichever card the mouse
    crossed on the way up, and the episode's menu still has it.
  - Cards are selected after a 250 ms rest, and Play's label follows the
    selection.
  - The season's own name is a heading over the episodes, when it says
    more than "Season N".
- **Faster test builds:**
  - `build-test.bat` skips unchanged parts.
  - `run_all.py` runs 4 browser tests at a time and reruns a failed one
    alone.
  - Note: the skip feature only works once the main checkout has the new
    script (after sync-main). Until then, builds ran the old script from
    the main checkout.

### The sync fix (PR #32)
- **The bug:** the 5-minute sync read remote docs with `pool.map`, which
  stops at the first exception. One Drive ReadTimeout made every later
  title fail with StopIteration, and the loop pushed 30 titles over docs
  it never read. A failed listing used to push every title.
- **The fix:** each read is its own future. An unread title isn't pushed
  that round, and nothing is when the listing fails.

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
- **0.6.0, refactor and workflow:** tests in GitHub Actions (now wanted),
  main.js split by area, and other cleanups.
- **Not planned:**
  - more anime sources;
  - preferring the same release group;
  - season-pack downloads (Download season is per episode).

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
   after the user confirms. One round = one branch = one PR.
4. Commits are under Marc Pelve, with no AI lines. Open PRs through the
   REST API (`gh api .../pulls`); the user deletes the "Generated by Claude
   Code" footer. The user merges, pushes tags and runs `.bat` files.
5. After each test round, read `%LOCALAPPDATA%\HomeMedia\logs\backend.log`
   through the connected folder: it found the sync bug and both season
   download failures.
6. For anything about TMDB's anime data, use the real survey output
   (`%LOCALAPPDATA%\HomeMedia\logs\anime_survey.json` on the dev PC), not
   invented fixtures.

## Next steps
1. **The user:**
   - Check the sync fix: launch the app, press Sync now, and confirm
     progress reaches the other PC.
   - Run `scripts\sync-main.bat` (parity and the new build-test.bat).
   - Update the HTPC to 0.4.0.
2. **0.4.x:** `docs/review-2026-12-09-v0.4.0.md`:
   - §1: a download cancelled during a season download comes back;
   - §3: the heading can repeat the show's name;
   - §5: Cocoscrapers' SyntaxWarnings are logged as ERROR;
   - then §2: lookups fail while downloads use the bandwidth.
3. **0.5.0** (above): start with a spike, a tiny Lua script that draws a
   button and sends a script-message, in both fullscreen modes.
4. **Still open from before:**
   - Publish the Google OAuth consent screen.
   - Bump CI's pinned mpv when shinchiro prunes the build.
   - The older reviews' remaining items.

## Gotchas learned
- **build-test.bat runs from the main checkout,** so a change to the
  script itself only takes effect after main has it.
- **Fixed waits in browser tests** (77 `wait_for_timeout` calls) miss on a
  loaded PC. `run_all.py` reruns a failed test alone and names it.
  Replacing the waits is a 0.6.0 job.
- **Downloads take the bandwidth from lookups.** A lookup during a fast
  download can come back empty (review §2).
- **TorBox:** a just-added cached torrent can give a download link that
  answers HTTP 400 for a moment. The error body is now logged.
- **nyaa ignores bare numbers in a query;** use quoted phrases with its
  OR syntax.
- **mpv's `display-names` is stale while paused;** use
  `display.app_monitor()`.
- **`pool.map` stops at the first exception;** use one future per item.
- Still true:
  - tests run on Windows too;
  - `window.__TAURI__` doesn't exist;
  - WebView2 ignores `window.close()`;
  - Torbox `mylist` is server-cached;
  - sync never deletes;
  - whole-doc pushes overwrite;
  - `desktop.exe` reuses anything on 127.0.0.1:8790.

## References
- **Data and DB (installed app):** `%LOCALAPPDATA%\HomeMedia\`. The
  settings table holds the credentials; never print or commit them.
- **Logs:** `%LOCALAPPDATA%\HomeMedia\logs\{shell,backend}.log`.
  backend.log adds, since 0.4.0:
  - `nyaa: SxEy, N queries, …`;
  - `scrape: N provider(s) still running after 5 s, dropped: …`;
  - `season download N: …`;
  - `download N: HTTP …: <body>`;
  - `rewatch: … is in progress again`;
  - `app window is on monitor …`.

  The survey and probe outputs are also in that folder.
- **Scripts:**
  - `scripts\build-test.bat`, `scripts\sync-main.bat`;
  - `scripts\anime_survey.py`, `scripts\anime_source_probe.py`,
    `scripts\scrape_timing.py`;
  - `scripts\measure.ps1`, `scripts\measure_home.py`,
    `scripts\hdr_check.py`.
- **Browser tests:** `desktop/tests/smoke_*.py`, all faked; `run_all.py`
  runs them.
- **Plan and results:** PLAN.md S18, `docs/plan-v0.4.0.md`.
- **Backlog:** `docs/review-2026-12-09-v0.4.0.md` first, then the older
  `docs/review-*.md`.
