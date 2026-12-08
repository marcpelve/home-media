# home-media

A lightweight native Windows media app to replace Kodi.

- Netflix-style browsing (TMDB metadata: posters, titles, years, genres,
  reviews, trending, search)
- One-click play: Cocoscrapers source-finding + Torbox resolution
- Offline: download a title to local disk for offline playback
- Playback: mpv (JSON IPC)
- Tracking: a local SQLite source of truth on each machine, synced across
  machines through per-title files in Google Drive (`My Drive/HomeMedia/`).
  Works fully offline; changes push when the connection returns.
- Trakt: optional one-time import of your existing watch history.

Stack: Tauri v2 shell (Rust + system webview) with a vanilla-JS frontend in
`desktop/`, Python/FastAPI + SQLite backend in `backend/`.

## Trakt sign-in (for the one-time history import)

Trakt is optional; the app works without it. It is only used to import your
past watch history (Settings -> Import from Trakt). To sign in (first time,
re-auth, or on a new machine), run:

    .venv/Scripts/python backend/trakt_auth.py

It prints a code and a URL. Open the URL in a browser, enter the code, and
approve. The tokens are then stored in the app's database (dev:
`data/home_media.db`; installed app: `%LOCALAPPDATA%\HomeMedia\home_media.db`;
Settings -> Trakt can also sign in from inside the app); the `client_id`
comes from `backend/.env` (`TRAKT_CLIENT_ID`). Re-run the command any time you
need to sign in again.

Not using Trakt? Hover the yellow Trakt dot in the top bar and choose
**Don't use Trakt** to hide it. Settings -> Trakt brings it back.

## Continue Watching and marking watched

Continue Watching shows what to watch next. A show stays in the row until
you've watched every episode that has aired: after the last episode you
finished, it offers the next one (or the one you're part-way through). Cards
are ordered by when you last watched.

Every card has a menu. Open it by **right-clicking**, pressing the **Menu
key** (or Shift+F10), or **holding Enter for about 1.4 seconds**; a red bar
fills across the card while you hold. A short Enter press still plays or
opens the card, when you let go of the key.

- **A movie:** Play, Open details, Mark watched / Unmark watched.
- **A show:** Open details, Mark show watched / Unmark show watched. On
  Continue Watching it also has Play (the next episode).
- **Continue Watching** cards also have **Remove from Continue Watching**.
  This syncs to your other PCs through Drive; the title comes back (on every
  PC) when you watch something in it again.
- **An episode** (on a show's page): Play, Mark / Unmark episode watched,
  Mark watched up to here, Mark / Unmark season watched.

The buttons on a show's page work the same way and always say what they'll
do for the selected episode. Marking a season or show only marks episodes
that have aired. Unmarking also resets the saved position. Changes sync to
your other PCs through Drive.

## Google Drive sync

Settings -> Sync -> **Connect Drive** (enter the Google Cloud OAuth client ID
and secret once under "Drive credentials"). After that:

- If Google rejects the stored sign-in (revoked, or expired), the app keeps
  working without sync. An amber **Google Drive** dot appears in the top bar,
  and Settings -> Sync shows **Reconnect Drive**. Sign in again in the browser
  tab it opens; the panel updates and syncs straight away.
- **Disconnect** forgets the sign-in on this PC only. Nothing in Drive is
  deleted, and the credentials and the HomeMedia folder are kept, so
  connecting again is one click.
- **Quitting with the power button** (top bar, Sync and quit) saves your
  position, stops mpv and syncs before the app closes. If Drive doesn't
  answer within 15 seconds, the app closes anyway, and the next sync from
  this PC sends what was left. Closing the window with its X button doesn't
  sync yet; use the power button when you're about to switch PCs.
- Sign-ins that die about every 7 days mean the Google OAuth consent screen is
  still in **Testing**. Publish it (Google Cloud Console -> APIs & Services ->
  OAuth consent screen -> Publish app); verification isn't needed for
  personal use.

## Playback

mpv plays fullscreen on the monitor the Home Media window is on, with hardware
decoding. Settings -> Playback picks how it shows video:

- **Exclusive fullscreen** (default): mpv takes over the monitor and times
  frames to its real refresh rate, with frame blending. It's the smoothest
  option. Switching away with Alt-Tab is slower, and the screen may blank
  briefly when entering or leaving fullscreen.
- **Fullscreen window**: a borderless window, so switching apps is instant.
  It's close to exclusive, but a little less smooth when your monitors run at
  different refresh rates.

Press `f` in mpv to leave or enter fullscreen. If you move mpv's window to
another monitor first, fullscreen follows it. Closing mpv (`q`) saves your
position, like Stop. mpv's stats overlay (`i`) shows the refresh rate and
dropped or mistimed frames. Why the modes look the way they do (and how Kodi
compares) is in `docs/playback-smoothness.md`.

mpv also loads your own `%APPDATA%\mpv\mpv.conf`, if you have one, underneath
the app's options.

## Logs and troubleshooting

The installed app writes two logs to `%LOCALAPPDATA%\HomeMedia\logs\`:

- `shell.log`: what the app window did at launch. It says whether it reused
  something already on port 8790 or started the bundled backend, if the
  backend executable was missing (antivirus quarantine), and if the backend
  exited in its first 30 seconds. On quit it logs `quit requested` and
  `stopped backend`.
- `backend.log`: the backend (rotating, 2 MB x 4). It records the data paths,
  the mpv path and whether it was found, each mpv start (its monitor and
  playback mode), the Drive sign-in state, startup errors with full
  tracebacks, and refused browser requests. Each sync started from the app
  logs one line: `sync (quit): pushed=1 pulled=0 error=None` from the power
  button, `sync (manual): ...` from Sync now.

If the window opens but nothing loads ("Backend didn't start"), read
`shell.log` first, then `backend.log`.

## Building

- **Releases come from CI only.** Push a `v*.*.*` tag, and
  `.github/workflows/release.yml` builds the backend (PyInstaller), bundles a
  pinned mpv build, builds and signs the installer, and publishes it with the
  updater manifest. Don't upload locally built installers to a release.
- **Test a branch** (dev PC): `scripts\build-test.bat <branch>` builds a
  pushed branch in a separate, reusable worktree (`C:\ai\repos\home-media-test`)
  and runs the tests first. Run
  `C:\ai\repos\home-media-test\desktop\src-tauri\target\release\desktop.exe`.
- **After a release** (dev PC): `scripts\sync-main.bat` brings the main
  checkout to `origin/main`, removes local branches that were merged and
  deleted on GitHub, prunes worktrees, and rebuilds main
  (`sync-main.bat nobuild` skips the build).
- **Local build by hand:**
  1. `cd backend && .venv/Scripts/python -m PyInstaller backend.spec --noconfirm --distpath dist`
  2. Copy `backend/dist/home-media` to `desktop/src-tauri/resources/home-media`.
  3. Run `desktop/src-tauri/build-tauri.bat`. It refreshes `desktop/dist`
     (`npm run build`, which stamps content hashes onto `main.js` and
     `styles.css` so the webview can't serve a cached old copy), copies
     `C:\ai\mpv\mpv.exe` next to the backend, and builds.
- The app window reuses **any** backend already listening on 127.0.0.1:8790.
  To test the bundled backend, stop the dev `uvicorn` first; otherwise you are
  testing the dev server.

See `PLAN.md` for the full design and phased build plan.
See `STATE.md` for the detailed log, `PROGRESS.md` for the phase checklist,
`HANDOFF.md` for the latest session handoff, `docs/review-2026-12-07-v0.2.6.md`
(then the older `docs/review-*.md` files) for the improvement backlog,
`docs/playback-smoothness.md` for the playback design, and `AGENTS.md` for
working conventions.
