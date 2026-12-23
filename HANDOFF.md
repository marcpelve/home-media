# Project Handoff: home-media

**Date:** 2026-12-19
**Branch:** `main` @ `9c3e8f2`, tagged and released as **v0.4.3** (plus the
docs PR that adds this file)
**Pick up here:** "Next steps" below. Low spec HDR has had its first real
run on the HTPC (2026-12-22 and 23) and works.

## Where things stand
- **v0.4.3 is released** by CI (workflow green):
  - The release is published, not a draft.
  - `latest.json` says 0.4.3, has the signature and points at
    `Home.Media_0.4.3_x64-setup.exe`. The link downloads (206).
  - The `.nsis.zip` and both `.sig` files are present.
  - The tag points at main's merge commit (`9c3e8f2`).
- **Dev PC:** round 1 was tested on a branch build (2026-12-19): logs clean,
  the changed-only sync, quitting mid-play reaching the HTPC, the
  recommendation rows. The two fixes from that testing (Because You Watched
  per tab, Low spec HDR) went into the release untested on a build, by the
  user's choice.
- **HTPC:** on 0.4.3, with Low spec on. Its TV is 4K at 29.97 Hz. HDR
  isn't available there: only one of the TV's HDMI ports passes HDR, and
  the Roku uses it, so Windows reports the display as `supported=False`.
  Every HDR title on the HTPC is converted to SDR. Test real HDR output on
  the dev PC.
- **Low spec on the HTPC:** a full Dexter: Original Sin episode and part of
  The Odyssey (both Dolby Vision profile 8), with no late-frame fallback.
  The user: The Odyssey looked and ran as it did in the manual tests.
- **Google sign-in:** unchanged since 0.4.2 (published, `drive.file` only,
  pages on gh-pages). The Google Cloud project's billing was unlinked on
  2026-12-18 (only the Drive API is used; sync kept working).
- **GitHub:** `main` and `gh-pages` (the website; keep it), plus this docs
  branch until it merges.

## What changed (and why)
STATE.md has one entry per step. PLAN.md S20 has the as-built notes.

### Sync panel (PR #41)
- **The report:** after a Sync now that pushed and pulled nothing, the panel
  still said "pending: 9" and "Last sync" was three days old.
- **Two causes:** the panel didn't re-render after Sync now; and "pending"
  counted every watch row newer than the last full sync, including the
  rows the startup pull brought in from the HTPC and titles the 30 s pusher
  had already pushed.
- **Now** pending counts titles: the pusher's queue and failures, plus this
  device's rows newer than the last full sync that the pusher hasn't pushed
  since. Sync now re-renders the panel; times are local.

### v0.4.3 round 1 (PR #42)
- **Recommendations from TMDB** (`app/recommendations.py`), the last two
  rows on Home: Recommended for You (the last ~10 titles' picks merged) and
  Because You Watched <title>. Trakt is import-only (no dot, no Trakt
  recommendations). The ask: Trakt stopped seeing the history when sync
  moved to Drive.
- **Because You Watched per tab** (from testing): Movies uses the last
  movie, TV the last show, Anime the last anime (Shows / Movies the last of
  that kind), All the last title. One row from the very last title left
  Movies and TV empty after an anime.
- **Low spec HDR** (from testing, `app/hdr_lowspec.py`): with HDR switching
  off, HDR and Dolby Vision titles stuttered on the HTPC while SDR was
  smooth. gpu-next's HDR-to-SDR conversion took 39 ms a frame on its 4K30
  TV, over the 41.7 ms budget. The user's console tests found vo=gpu + the
  fast profile, keeping display-resample + interpolation, close to SDR
  (~27 ms). Settings > Playback > HDR > "On an SDR screen": Best quality
  (default) or Low spec. Applied while the file is still paused; mpv
  restarts before the next file; falls back to video-sync=audio only when
  frames keep coming late (not for the start, pauses, unpauses, seeks).
  Dolby Vision profile 5/10 keeps gpu-next.
- **Sync:** the 5-minute sync downloads only the docs whose Drive version
  changed (`remote_seen`): `0 read, 156 unchanged` on a quiet sync.
- **Quitting:** Drive pushes get their own budget (13 s in all, 3 s per
  request), so the app isn't closed in the middle of replacing a title.
- **Fixes:** each Anime row fails on its own; the Library's offline lookup
  finds shows' cached details; the backend answers only requests addressed
  to a local host.

### Release (PR #43)
Version 0.4.3 in the five files. Merged right after #42.

## Decisions for the next releases
- **0.5.0, play next and skip intro:** unchanged (docs/plan-v0.4.0.md):
  bundled mpv Lua buttons, auto-play on with a 10 s countdown, "Still
  watching?" after 2 episodes, the Next button at the credits chapter or
  90%, prefetch at 85%, HDR kept between HDR files, skip intro only when
  the times are known (chapters, or AniSkip for anime).
- **0.6.0, UI/UX improvements:** details to come from the user. It used to
  be the refactor release; that work (tests in GitHub Actions, main.js split
  by area) moved up into 0.4.5 (the user, 2026-12-23).
- **Not planned:** more anime sources; preferring the same release group;
  season-pack downloads; refresh-rate switching; external subtitles.

## How work is done
1. Runtime experiments first where possible: mpv's console (backtick),
   `i` / `I` for stats (page 1: drops; page 2: frame timings), Win+Alt+B
   for HDR, `scripts/hdr_check.py`. Low spec came out of this.
2. Push a branch, with no PR yet. The user builds it with
   `C:\ai\repos\home-media\scripts\build-test.bat <branch>`.
   - Always run it from the main checkout.
   - It skips the unchanged backend and browser test steps; `set FORCE=1`
     runs all of them.
   - The test worktree has no venv: use
     `C:\ai\repos\home-media\backend\.venv\Scripts\python`.
3. Batch several changes per build: rebuilds are slow. Open the PR only
   after the user confirms. Docs-only and version-bump PRs can go up
   straight away. Fixes from one test round go on that round's branch
   (check `git ls-remote --heads origin` before opening a separate PR).
4. Commits are under Marc Pelve with
   `8886099+marcpelve@users.noreply.github.com` (the gmail address is
   refused, GH007), with no AI lines. Open PRs through the REST API
   (`gh api .../pulls`); the user deletes the "Generated by Claude Code"
   footer. The user merges, pushes tags and runs `.bat` files.
5. After each test run on the dev PC, read
   `%LOCALAPPDATA%\HomeMedia\logs\backend.log` through the connected
   folder. On the HTPC, follow AGENTS.md, "Testing on the HTPC".
6. Use real data: the dev PC's database (a read-only copy; never the
   settings table), its TMDB cache, the anime survey output, captured TMDB
   responses. The For You numbers in the new review came from that cache.
7. Independent pieces of work can run in parallel (separate worktrees or
   agents), within reason.

## Next steps
1. **The user:**
   - Run `scripts\sync-main.bat` (parity with main, rebuild).
   - The one check left from review 2026-12-19 §3: on the HTPC, play an
     SDR title right after an HDR one without closing the app (backend.log:
     `restarting mpv: ... (hdr low spec was on)`), the way AGENTS.md,
     "Testing on the HTPC" describes.
2. **0.4.x:** `docs/review-2026-12-19-v0.4.3.md`, in its "Suggested
   order": §3 (Low spec on the HTPC), §1 (For You per tab), §2 (record our
   own pushes' Drive version).
3. **0.5.0** (above): start with a spike, a tiny Lua script that draws a
   button and sends a script-message, in both fullscreen modes. Note for
   Low spec: the buttons must survive the vo change.
4. **Still open from before:**
   - Review 2026-12-09 §4: when the HTTP 400 shows up in backend.log,
     read its body (not seen since 2026-12-09).
   - Bump CI's pinned mpv when shinchiro prunes the build.
   - The older reviews' remaining items.

## Gotchas learned
- **HDR on an SDR screen is a GPU cost, not a sync problem:** read mpv's
  frame timings (stats page 2) before touching timing options. A new frame
  must fit in 1/fps; with display sync, the redraws per refresh count too.
- **vo=gpu redraws are expensive without the fast profile** (~20 ms each:
  it converts again). The fast profile makes them "redraw cached frame"
  (~6 ms).
- **interpolation does nothing with video-sync=audio:** it needs a
  display-synced mode.
- **The HTPC's TV runs at 29.97 Hz**, so 24 fps content has a 1.25 cadence
  (1,1,1,2); interpolation smooths it.
- **Options changed at runtime stay for the next file** unless mpv is
  restarted (`MpvClient.mark_needs_fresh_start`).
- **A row filtered by tab after it's built can come out empty:** build per
  tab (`recommendations.CATS`).
- **A push replaces the Drive file** (new id), so the changed-only sync
  reads our own pushes once more (review 2026-12-19 §2).
- Still true:
  - don't change the Google OAuth client (`drive.file` belongs to it), and
    don't widen the Drive scope;
  - removing the app's access in the Google account cancels the sign-in on
    every PC;
  - Drive can take more than 5 s for a small file (reads allow 15 s and
    retry once);
  - browser tests wait for `navPush` after `#power`;
  - build-test.bat runs from the main checkout; fixed waits in browser
    tests miss on a loaded PC (`run_all.py` reruns a failed test alone);
  - TorBox can answer HTTP 400 for a moment on a just-added torrent; nyaa
    ignores bare numbers in a query; mpv's `display-names` is stale while
    paused; `pool.map` stops at the first exception;
  - tests run on Windows too; `window.__TAURI__` doesn't exist; WebView2
    ignores `window.close()`; Torbox `mylist` is server-cached; sync never
    deletes; whole-doc pushes overwrite; `desktop.exe` reuses anything on
    127.0.0.1:8790.

## References
- **Data and DB (installed app):** `%LOCALAPPDATA%\HomeMedia\`. The
  settings table holds the credentials; never print or commit them.
- **Logs:** `%LOCALAPPDATA%\HomeMedia\logs\{shell,backend}.log`. New in
  0.4.3:
  - sync lines end with `, N read, M unchanged`;
  - `hdr low spec: ...` (applied, not needed, or Dolby Vision profile kept);
  - `restarting mpv: ... (hdr low spec was on)`;
  - `hdr low spec: N late frames in M checks ...; switched to
    video-sync=audio for this file`.
- **Website:** `gh-pages` branch, served at
  `https://marcpelve.github.io/home-media/` (`index.html`,
  `privacy.html`, `terms.html`). The privacy policy describes what the
  app does with Drive data; update it if that changes (0.4.3 didn't).
- **Scripts:** `scripts\build-test.bat`, `scripts\sync-main.bat`,
  `scripts\anime_survey.py`, `scripts\anime_source_probe.py`,
  `scripts\scrape_timing.py`, `scripts\measure.ps1`,
  `scripts\measure_home.py`, `scripts\hdr_check.py`.
- **Browser tests:** `desktop/tests/smoke_*.py` (16), all faked;
  `run_all.py` runs them. Backend: 666 tests.
- **Plan and results:** PLAN.md S20, `docs/plan-v0.4.3.md`,
  `docs/playback-smoothness.md` ("HDR on an SDR screen").
- **Backlog:** `docs/review-2026-12-19-v0.4.3.md` first, then the older
  `docs/review-*.md`.
