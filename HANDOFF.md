# Project Handoff: home-media

**Date:** 2026-12-08 (evening)
**Branch:** `main` @ `5df366e`, tagged and released as **v0.3.0** (plus the
docs PR that adds this file)
**Pick up here:** "Next steps" below. v0.3.0 is done: all 24 planned items
shipped, and the HTPC resource check passed.

## Where things stand
- **v0.3.0 is released** by CI (workflow green):
  - The release is published, not a draft.
  - `latest.json` says 0.3.0, has the signature and points at
    `Home.Media_0.3.0_x64-setup.exe`. The link downloads.
  - The `.nsis.zip` and both `.sig` files are present.
  - The tag points at main's merge commit (`5df366e`).
- **How it shipped:** three rounds, each built and tested by the user on the
  dev PC before its PR:
  - round 1, PR #19;
  - round 2, PR #20;
  - round 3, PR #21;
  - the release bump, PR #22.

  Before that: the plan (#16), `scripts/measure.ps1` (#17) and the v0.2.6
  baseline (#18).
- **Dev PC:** everything was tested on branch builds. The HDR switching was
  tested on the dev monitor: HDR on for the HDR10+/Dolby Vision file, back
  to SDR on close, nothing for an SDR file.
- **HTPC:**
  - It ran the 0.3.0 release candidate (a local build with the same pinned
    mpv as 0.2.6) for the resource check, which passed (below).
  - It is still on that local build. Install the official
    `Home.Media_0.3.0_x64-setup.exe` from the release page once ("Do not
    uninstall"): the updater won't offer the same version.
  - "Remove from Continue Watching" syncing was tested between the two PCs.
- **GitHub:** only `main` (plus this docs branch until it merges).

## What changed in v0.3.0 (and why)
Per-item design: `docs/plan-v0.3.0.md`. STATE.md has one entry per round.

### Round 1: foundations (PR #19)
- **The backend tracks progress** (`app/playback.py`, `PlaybackWatcher`):
  - It polls mpv every 2 s, saves every 10 s and on pause, and marks a title
    watched at 90%. The webview's polling used to stop whenever you left Now
    Playing.
  - All mpv commands share one RLock. Drive pushes run in a worker thread.
- **Now Playing closes when the file ends** or mpv closes. A source that
  never starts shows "Couldn't play this file" after 45 s.
- **Downloads get seasons:**
  - New `downloads.season` and `downloads.error` columns; the migration
    backs the DB up first.
  - Files go to `Show/Season 01/Show S01E02.ext`, one file per title.
  - Progress is written at most once a second, and every failure stores a
    reason.
  - A download cut off by quitting says "Stopped when the app closed".
- **Clean shutdown:**
  - The window's X goes through the same flow as the power button
    (`exitAndSync`), and asks first only while a download runs.
  - The shell asks the backend to stop (`POST /shutdown`) and kills it only
    after 5 s.
  - Only one full sync runs at a time.
  - Leaving the app pushes only the titles changed on this PC (`leave_sync`,
    no pull). Closing went from 7-10 s to about 3 s.

### Round 2: settings and the playback flow (PR #20)
- **Settings:**
  - It is a registry (`SETTINGS` in main.js) of five categories: Playback,
    Language, Accounts, Storage, About.
  - Only the open category loads.
  - It handles its own keys: Up/Down within a card, Left/Right between cards.
- **The update bubble works.** It compared the shell's result with `true`.
  It is now amber, names the version and re-checks every 12 h.
- **One-click Play:**
  - The top source plays, with a status box showing each step. Settings
    > Playback > Play button: always show the list, or "if it fails": open
    the list or try the next 3.
  - A Sources button, and "Choose source…" / "Download" in the card menus.
  - The source list takes keyboard focus and shows errors inline.
- **Source cache:** 30 min, keyed strictly by (tmdb_id, type, season,
  episode). The answer echoes its key and the picker checks it.
  Torbox "not cached" is re-checked after 6 h.
- **Languages:**
  - Every `/play` sets `alang`/`slang` over IPC: the original language first
    for non-English titles, English subtitles when the audio isn't English,
    and forced subtitles always.
  - Over IPC because a launch option the bundled mpv rejects stops mpv from
    starting.
- **Air dates on episode cards.** TMDB details for shows still airing
  refresh every 12 h.
- **`build-test.bat` runs the browser tests** (`desktop/tests/run_all.py`).

### Round 3 (PR #21)
- **Home:** Continue Watching looks titles up 4 at a time, without the IMDb
  request. Cold load 2,403 → 1,016 ms and warm 111 → 59 ms
  (`scripts/measure_home.py`).
- **"Remove from Continue Watching" syncs:** `hidden_at` in the title doc,
  with `DOC_VERSION` still 1.
- **HDR switching, like Kodi** (`app/hdr.py`):
  - mpv's HDR output is right when Windows HDR is on, but mpv can't switch
    Windows HDR on itself.
  - For a PQ/HLG video, the app turns Windows HDR on for mpv's display: Win11
    24H2's `SET_HDR_STATE`, else `SET_ADVANCED_COLOR_STATE`.
  - It turns HDR off when playback ends, and only if it turned it on itself.
    A crash's switch is undone at the next launch.
  - Settings > Playback > HDR. `scripts/hdr_check.py` reads and toggles a
    display.

### The release gate (item 23)
The HTPC ran 0.3.0 against the v0.2.6 baseline: total memory −3.5% to +6.7%
and CPU −0.9 to +1.6 points, both under the thresholds (+15%, +2 points).
- Playing is lighter.
- Downloading CPU rose: the download speed wasn't recorded, so item 20's
  effect is unproven.
- The backend is 15-23 MB larger.

Details are in `docs/perf-baseline.md`.

## How work is done
1. Runtime experiments first where possible: mpv's console, Win+Alt+B for
   HDR, `scripts/hdr_check.py`.
2. Push a branch, with no PR yet. The user builds it with
   `C:\ai\repos\home-media\scripts\build-test.bat <branch>`. It runs the
   backend and browser tests, then builds.
   - Always run it from the main checkout. It refuses to run from the test
     worktree.
   - The test worktree has no venv: use
     `C:\ai\repos\home-media\backend\.venv\Scripts\python`.
   - The test worktree is a detached checkout. To get a newer commit there
     without building, run `git checkout --detach origin/<branch>` after a
     fetch.
3. Open the PR only after the user confirms. One round = one branch = one PR.
4. Bigger rounds run as parallel tracks:
   - one worktree and one branch per track, with agreed file boundaries;
   - merge them into `v0.3.0/round-N` and run every test on the merge;
   - never use `git stash` across worktrees.
5. Commits are under Marc Pelve, with no AI lines. Open PRs through the REST
   API (`gh api .../pulls`), and the user deletes the "Generated by Claude
   Code" footer. The user merges, pushes tags and runs `.bat` files.
6. To check something on a PC, read `%LOCALAPPDATA%\HomeMedia\logs` through
   a connected folder.
7. A release candidate for a resource check:
   - build `release/vX.Y.Z` with `MPV_SOURCE` set to the pinned mpv from
     `release.yml` (download it, check the sha256, extract with 7-Zip), so
     the comparison is like for like;
   - install `target\release\bundle\nsis\Home Media_X.Y.Z_x64-setup.exe` on
     the HTPC;
   - run `measure.ps1` there.

## Next steps
1. **HTPC:** install the official 0.3.0 setup over the local RC build. Then
   play an HDR title there to check the TV switches into HDR and back.
2. **The backlog for 0.3.x/0.4.0:** `docs/review-2026-12-08-v0.3.0.md` (new;
   its "Suggested order" is the starting point). Done since the release:
   HDR switches before the film starts (§8). Declined: tests in the release
   workflow (§1). Skipped while there's no autoplay: §2. PROGRESS.md "Later"
   still has `measure.ps1` recording download speed.
3. **Still open from before:** publish the Google OAuth consent screen; bump
   CI's pinned mpv when shinchiro prunes the 2026-11-11 build; remaining
   items in the older reviews.

## Gotchas learned
- **Tests run on Windows too** (`build-test.bat`).
  - Nothing Linux-only: no `os.name` assumptions, no `zoneinfo` (Windows
    Python has no tzdata), no timing races (wait for the final element, not
    the first overlay).
  - `backend/tests/conftest.py` keeps the app's HDR switcher away from real
    displays.
- **A build that fails its tests leaves the previous `desktop.exe` in
  place.** If a test shows "no change", check the build log first: the first
  HDR test ran the old build.
- **Running `build-test.bat` from the test worktree** replaced the script
  mid-run: Notepad opened and it printed BUILD OK without building.
- **mpv follows Windows HDR changes mid-playback**, so the switch can happen
  after load. The display goes black for 1-2 s (about 24 dropped frames).
- **`video-params` is read as one map** (`gamma` is the transfer). Every HDR
  outcome is logged as `hdr: ...` in backend.log.
- **Settings and overlays move real DOM focus.** `focusables()` returns
  nothing while either is open; their own keydown handlers stop
  propagation.
- **Whole-doc pushes overwrite:** never push a title this PC didn't change
  (the reason `leave_sync` doesn't push everything).
- Still true:
  - `window.__TAURI__` doesn't exist (use `tauriInvoke`);
  - WebView2 ignores `window.close()`;
  - Torbox `mylist` is server-cached;
  - sync never deletes;
  - build API fixtures from the API;
  - `desktop.exe` reuses anything on 127.0.0.1:8790.

## References
- **Data and DB (installed app):** `%LOCALAPPDATA%\HomeMedia\`. The settings
  table holds the credentials; never print or commit them. It also holds
  `hdr_switched_display` while the app has HDR switched on.
- **Logs:** `%LOCALAPPDATA%\HomeMedia\logs\{shell,backend}.log`.
  - shell.log: `close requested…`, `quit requested`,
    `stopped backend (graceful|killed)`.
  - backend.log:
    - `sync (quit|close|manual): …`;
    - `languages for …`;
    - `continue watching: N titles, M TMDB fetches, X ms`;
    - `hdr: …`;
    - `watching …` / `session end …`.
- **Scripts:**
  - `scripts\build-test.bat`, `scripts\sync-main.bat`;
  - `scripts\measure.ps1` (resources), `scripts\measure_home.py` (Home
    load), `scripts\hdr_check.py` (HDR per display).
- **Browser tests:** `desktop/tests/smoke_*.py`, all faked; `run_all.py`
  runs them all.
- **Plan and results:** PLAN.md S17, `docs/plan-v0.3.0.md`,
  `docs/perf-baseline.md`, `docs/playback-smoothness.md` (HDR section).
- **Backlog:** `docs/review-2026-12-08-v0.3.0.md` first, then the older
  `docs/review-*.md`.
