# Project Handoff: home-media

**Date:** 2026-12-05
**Branch:** `main` @ `0979810`, tagged and released as **v0.2.3**
**Pick up here:** "Next steps" below. The improvement backlog is
`docs/review-2026-12-05.md` (today's work plus what's still open from
`docs/review-2026-11-28.md`).

## Where things stand
- **v0.2.3 is released** by CI (run 47576611419, every step green):
  - The GitHub release "Home Media v0.2.3" is published and marked latest.
  - Assets: `Home.Media_0.2.3_x64-setup.exe` + `.sig`, the
    `.nsis.zip` updater package + `.sig`, and `latest.json`.
  - `latest.json` has version 0.2.3, platform `windows-x86_64`, a signature,
    and points at the setup `.exe`.
- **The dev PC runs a local build of `main` @ `51da84d`.** That's the same code
  as v0.2.3 apart from the version number. 272 backend tests passed on that PC.
  Its DB was migrated to the new title identity; the backup is
  `%LOCALAPPDATA%\HomeMedia\home_media.db.pre-type-identity.bak`.
- **The second PC is still on v0.2.2.** Updating it through the in-app updater
  is the first real end-to-end updater test.
- **The repo is clean.** GitHub has only `main`. The old phase worktrees
  (`home-media-mpv`, `-p0a`, `-p0b`, `-p1`, `-p2`) and the test worktree are
  removed, nine merged local branches are deleted, and the empty
  `home-media-torbox` folder is gone. `C:\ai\repos` holds `home-media` plus
  unrelated repos.

## What changed today (PRs #3-#6)

### Playback (mpv): #3, #5
- **Before v0.2.3, mpv was launched with no options.** It ran on mpv's
  defaults: no hardware decoding, audio-clock timing, a window on the primary
  monitor. Every launch now gets `--hwdec=auto-safe --fs` plus the options of
  the chosen playback mode (`BASE_ARGS` / `PLAYBACK_MODES` in
  `backend/app/mpv.py`).
- **mpv opens on the app's monitor.** `backend/app/display.py` finds the
  Home Media window (owner process = the backend's parent `desktop.exe`, else
  the window titled "Home Media" for dev runs) and returns its index in
  `EnumDisplayMonitors` order, which is how mpv numbers `--screen` on Windows.
  Only `--screen` is passed, never `--fs-screen`, so fullscreen follows the
  window if you move it to another monitor and press `f`.
- **Settings → Playback** (`playback_mode`, validated against `PLAYBACK_MODES`):
  - `exclusive` (default): `--d3d11-exclusive-fs=yes`, display-resample,
    interpolation (`tscale=oversample`). Smoothest.
  - `windowed-resample` ("Fullscreen window"): `--d3d11-exclusive-fs=no`,
    `--d3d11-flip=no` (copy presentation model), display-resample,
    interpolation, `--swapchain-depth=1`. Roughly 95% of Kodi's smoothness,
    with instant app switching.
  - A third, Kodi-style mode (`video-sync=audio`) tested worst and was
    removed. A saved `windowed-kodi` falls back to `exclusive`.
  - `MpvClient.ensure_running(screen, mode)` restarts mpv when either one
    changes, because mpv reads them only at startup.
- **Why these options:** see `docs/playback-smoothness.md`. On a PC with mixed
  refresh rates (160 Hz + 60 Hz here), Windows' compositor runs at 160 Hz. mpv
  timed frames from DXGI's presentation feedback, which through the compositor
  is wrong, so it "corrected" frames that weren't late. Kodi never reads that
  feedback. Exclusive fullscreen gets the real vsync; the copy model has no
  feedback at all.

### Title identity: (TMDB id, type), #4
- **The bug.** TMDB numbers movies and shows separately: tv 79744 is The
  Rookie, movie 79744 is *Susanna tutta panna* (1957). The DB keyed titles by
  `tmdb_id` alone, and Continue Watching resolved cards with the untyped,
  movie-first TMDB lookup. The Rookie's card became the movie, focusing it
  wrote the movie into `titles`, and Drive sync spread it as
  `movies/79744.json`.
- **The fix: `(tmdb_id, type)` is a title's identity everywhere.**
  - `db._migrate_type_identity` (startup, idempotent):
    - adds `type` to `watch_progress` and `downloads` and backfills it;
    - creates a unique index on `titles(tmdb_id, type)` and an index on
      `watch_progress(title_id, type)`;
    - on the migrating start only, sets movie rows that have episode progress
      back to tv;
    - copies the DB to `<db>.pre-type-identity.bak` first.
  - Every read and write of titles, progress and downloads matches the type.
  - Sync docs are built and merged by the key's type. Episode rows inside a
    movie doc (pushed by the old bug) are dropped.
  - Continue Watching uses `title_typed`.
  - APIs take an optional `type`; when it's missing,
    `title_identity.resolve_type` infers it.
  - The frontend sends the type on every call.
- **`watch_progress.title_id` and `downloads.title_id` hold the TMDB id,**
  not `titles.id` (the schema's `REFERENCES titles(id)` is misleading).

### Progress saving: #5
- **The bug.** The type change keyed the frontend detail cache as
  `detail:<id>:<type>`, but the Now Playing route still read `detail:<id>`. Now
  Playing got `{}`, so every autosave and Stop save went out without a
  `title_id`, got a 422, and the frontend swallowed the error. Nothing saved
  until `1f6d44b`.
- **The fix.**
  - `detailKey(id, type)` (`main.js`) is the only way to build that key.
  - Navigation to Now Playing carries the type.
  - On a cache miss, Now Playing falls back to `{id, _type}` from the
    navigation, so saving still works.
- **Closing mpv first used to save 0.** In exclusive fullscreen the app's Stop
  button is behind mpv, so mpv gets closed with `q` first. A save then got no
  position and stored 0. Now:
  - `MpvClient.last_position` keeps the last position read;
  - `/play/progress` uses it, and never stores a missing position
    (`{"saved": false}`);
  - Now Playing notices mpv closed, saves and goes back.

### Release: #6
- Version 0.2.2 → 0.2.3 in five files (`desktop/package.json`,
  `package-lock.json` ×2, `tauri.conf.json`, `Cargo.toml`, `Cargo.lock`).
- The tag `v0.2.3` was pushed from the dev PC with the user's credentials.

## How work is done now (agreed 2026-12-05)
1. **Try runtime experiments first,** for example mpv console commands (open
   it with `` ` ``: `set d3d11-flip no` and so on).
2. **Push code to a branch, with no PR yet.** Build it on the dev PC in a
   separate test worktree, so the main checkout isn't touched. The build steps
   are below; `build-tauri.bat` hardcodes the main checkout, so a worktree
   build has to run the same steps itself.
3. **The user tests the build on the dev PC.**
4. **Open a PR only after the user confirms,** with the test results in the
   description.

Commits go under the user's name (Marc Pelve), with no AI co-author or
session lines.

## Next steps
1. **Update the second PC to v0.2.3** through its in-app updater. That confirms
   the updater end to end, migrates its DB (with a backup), and stops it
   pushing untyped rows. Check `logs\backend.log` afterwards.
2. **Optional:** delete the stale `My Drive/HomeMedia/movies/79744.json`.
   v0.2.3 ignores it.
3. **Work through `docs/review-2026-12-05.md` in its suggested order.** First:
   the mpv command lock (§1.2, likely also the seek crash), surfacing
   failed progress saves (§1.1), a headless frontend test (§5.1).
4. **Publish the Google OAuth consent screen** (Testing → In production) to
   stop the ~7-day Drive sign-in expiry. Still open.
5. **When CI's pinned mpv (`20261111`) is pruned upstream,** bump `MPV_URL` /
   `MPV_SHA256` in `release.yml` (review §5.5).

## Gotchas learned today
- **TMDB ids are per type.** Never look a title up, store it or cache it by id
  alone. Use the typed endpoints (`/tmdb/title/{id}?type=`) and `detailKey`.
- **Errors swallowed by `.catch(() => {})` hide real bugs.** The save bug was
  only found by reading `updated_at` in the user's DB.
- **The dev backend reads `DB_PATH` from `backend/.env`,** not from the
  environment. A test harness that sets `DB_PATH` in the environment still
  writes to `data/home_media.db`.
- **Mixed refresh rates change everything for video timing.** Kodi and mpv
  present identically through the compositor (PresentMon: "Composed: Flip",
  160/s). What differs is whether the player trusts presentation feedback.
- **mpv's stats (`i`):** "estimated" refresh ≠ "specified" means the timing
  feedback doesn't match the monitor. Climbing Mistimed/Delayed counters mean
  mpv is fighting it. A few dozen right after start is normal.
- **A personal `%APPDATA%\mpv\mpv.conf` exists on the dev PC** and loads
  underneath the app's options (review §3.3).
- **PowerShell function names are case-insensitive.** A helper named `Git`
  that calls `git` calls itself. Name helpers `Invoke-Git` and call `git.exe`.
- **Windows checkouts differ from the repo only by line endings** (CRLF). A
  worktree can show as "dirty" with identical content. Compare
  CR-stripped content before treating it as changed work.
- Still true:
  - `desktop.exe` reuses anything on 127.0.0.1:8790, so close Home Media and
    any dev uvicorn before testing a build.
  - The dev uvicorn uses `data/`; the packaged app uses
    `%LOCALAPPDATA%\HomeMedia`.

## References
- **Data + DB (installed app):** `%LOCALAPPDATA%\HomeMedia\`. The settings
  table holds Torbox/TMDB/Drive credentials; never commit or print them.
- **Logs:** `%LOCALAPPDATA%\HomeMedia\logs\{shell,backend}.log`. Each mpv
  start logs its monitor index and mode.
- **mpv:** local builds bundle `C:\ai\mpv\mpv.exe`; CI bundles shinchiro
  `20261111` (review §5.3).
- **Release:** bump the version in the five files, merge, then push a `v*.*.*`
  tag on `main`. `.github/workflows/release.yml` builds, bundles mpv, signs and
  publishes.
- **Local build:**
  1. `cd backend && .venv/Scripts/python -m PyInstaller backend.spec --noconfirm --distpath dist`
  2. Copy `backend/dist/home-media` to `desktop/src-tauri/resources/home-media`.
  3. `cd desktop/src-tauri && cmd.exe /c build-tauri.bat`
- **Playback background:** `docs/playback-smoothness.md`. **Backlog:**
  `docs/review-2026-12-05.md`, then `docs/review-2026-11-28.md`.
