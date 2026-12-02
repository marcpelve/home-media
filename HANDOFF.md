# Project Handoff: home-media

**Date:** 2026-12-02
**Branch:** `main` @ 9166e1a, tagged and released as **v0.2.2**
**Pick up here:** the "Next steps" below. The improvement backlog is
`docs/review-2026-11-28.md`, whose progress note says what's done.

## Where things stand
- PR #1 (CORS lockdown + doc refresh) is merged. On the dev PC, 228 tests
  passed and the app works against the locked-down backend (every request 200 OK).
- PR #2 is merged and released as v0.2.2 by CI. The release commit also fixed
  the updater endpoint (`{filename}` was never substituted) and the
  latest.json format; see STATE.md. v0.2.1 installs can't auto-update.
- The v0.2.2 release was verified after CI finished (every workflow step green):
  - `releases/latest/download/latest.json` (the app's updater URL) serves
    version 0.2.2 in the `platforms` format, pointing at the signed setup
    `.exe`. Its signature equals the `.exe.sig` asset.
  - The installer holds the CI backend (Python 3.12, no dev packages),
    `mpv.exe` + `d3dcompiler_43.dll`, and the new modules (`app.logsetup`,
    `app.routers.drive`).
- PR #2 was verified on the dev PC before merging: 240 tests passed,
  a local PyInstaller + Tauri build was made, and the app was launched with
  port 8790 free so the bundled backend actually ran. The user reconnected
  Drive in the rebuilt app; it synced with nothing pending and no error.

## What PR #2 does
- **File logging** to `%LOCALAPPDATA%\HomeMedia\logs\`:
  - `backend.log` (`backend/app/logsetup.py`, frozen builds only): rotating,
    2 MB x 4. Covers startup info, data paths, the mpv path and whether it was
    found, the Drive sign-in state, uvicorn errors including bind failures,
    print()/stderr output, uncaught exceptions in any thread, and refused
    origins. Access lines are off.
  - `shell.log` (`lib.rs`): reuse of :8790 vs starting the bundled backend, a
    missing backend exe (antivirus), spawn errors, and an early backend exit in
    the first 30 s.
- **mpv bundled.** It had never shipped, so playback only worked on the dev
  PC through the `C:/ai/mpv` fallback. `release.yml` now downloads a pinned,
  sha256-checked shinchiro build next to the backend, and `build-tauri.bat`
  copies the local mpv.
- **Root cause of "window opens, backend doesn't start"** (very likely the
  second PC): Google refused the stored Drive refresh token
  (`token endpoint 400`), which raised out of the startup lifespan, so the
  backend exited with code 3. Offline + expired access token did the same, and
  both also killed the 5-minute sync loop. Now a refused refresh pauses sync
  and stores `drive_auth_error`; network errors are only logged; startup and
  the loop guard every cloud error.
- **Signing back in works.** On main there was no way back: "connected" was
  shown for dead tokens, with no reconnect or disconnect. Now:
  - `/drive/status` has `needs_reconnect`, `pending` and `connect_error`.
  - The browser callback ends the attempt on success, cancel
    (`?error=access_denied`) or error, and shows a readable page. A stale link
    doesn't clobber a newer attempt.
  - New `POST /drive/disconnect` keeps the client credentials and the
    HomeMedia folder.
  - Sync panel: an amber message with Reconnect Drive / Disconnect; a healthy
    connection still offers Reconnect / Disconnect links. A successful
    reconnect syncs straight away.
  - A top-bar **Google Drive** dot appears when the sign-in dies.
- **Stale frontend in builds fixed.** `build-tauri.bat` never refreshed
  `desktop/dist` (`beforeBuildCommand` is empty), and WebView2 cached
  `main.js?v=2`, so local builds (and likely installed updates) ran old JS.
  `build-tauri.bat` now runs `npm run build`, and `desktop/scripts/build.cjs`
  stamps content hashes onto `main.js` / `styles.css`.

## Next steps
1. Install v0.2.2 by hand on both PCs from the GitHub release (v0.2.1's
   updater can't see it). Never upload a local build to a release (v0.2.1's
   `setup.exe` was a local Python 3.14 build that didn't match its `.sig` /
   `latest.json`).
2. On the second PC: launch v0.2.2 and reconnect Drive if the amber dot
   shows. If anything still fails, read
   `%LOCALAPPDATA%\HomeMedia\logs\shell.log`, then `backend.log`.
3. Publish the Google OAuth consent screen (Testing -> In production;
   unverified is fine for personal use) to stop the ~7-day sign-in expiry.
4. When the pinned mpv 404s (shinchiro prunes old releases), bump
   `MPV_URL` / `MPV_SHA256` in `release.yml`. The API lists each asset's sha256
   `digest`. Alternatively, mirror the archive in this repo's releases.
5. Review backlog: `docs/review-2026-11-28.md`. What's left of its first batch:
   - the mpv command lock (§1.2, likely the seek crash);
   - the Torbox negative-cache TTL (§1.3);
   - download progress throttling (§3.1);
   - moving the Drive push off the event loop (§3.2);
   - pinning Python dependencies (§5.3);
   - a CI test workflow (§5.4).
6. Still open from before: clean-machine installer run, the in-app updater
   end-to-end test (first possible on v0.2.2 -> v0.2.3), the
   downloads / Failed-downloads UI test, and the optional Host-header check.

## Housekeeping
- The merged PR branches `fix/cors-and-docs` and `feat/logging-bundle-mpv` still
  exist on GitHub. They are safe to delete (Delete branch on PR #1 / #2).

## Gotchas learned this session
- `desktop.exe` reuses **anything** on 127.0.0.1:8790. Stop the dev uvicorn
  before testing the bundled backend. `shell.log` says which one ran.
- The dev uvicorn uses `data/` in the repo, while the packaged backend uses
  `%LOCALAPPDATA%\HomeMedia`. They have different DBs, so different Drive
  tokens and settings.
- When git runs from a Linux shell against this Windows checkout, pass
  `-c core.autocrlf=true`. Otherwise every file shows as modified (CRLF).

## References
- Data + DB (installed app): `%LOCALAPPDATA%\HomeMedia\` (the settings table
  holds Torbox/TMDB/Drive credentials; never commit or print them).
- Logs: `%LOCALAPPDATA%\HomeMedia\logs\{shell,backend}.log`.
- Release: push a `v*.*.*` tag; `.github/workflows/release.yml` builds, bundles
  mpv, signs and publishes.
- Local build: PyInstaller (`cd backend && .venv/Scripts/python -m PyInstaller
  backend.spec --noconfirm --distpath dist`), copy `backend/dist/home-media` to
  `desktop/src-tauri/resources/home-media`, then
  `cd desktop/src-tauri && cmd.exe /c build-tauri.bat`.
