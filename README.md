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
- Sign-ins that die about every 7 days mean the Google OAuth consent screen is
  still in **Testing**. Publish it (Google Cloud Console -> APIs & Services ->
  OAuth consent screen -> Publish app); verification isn't needed for
  personal use.

## Logs and troubleshooting

The installed app writes two logs to `%LOCALAPPDATA%\HomeMedia\logs\`:

- `shell.log`: what the app window did at launch. It says whether it reused
  something already on port 8790 or started the bundled backend, if the
  backend executable was missing (antivirus quarantine), and if the backend
  exited in its first 30 seconds.
- `backend.log`: the backend (rotating, 2 MB x 4). It records the data paths,
  the mpv path and whether it was found, the Drive sign-in state, startup
  errors with full tracebacks, and refused browser requests.

If the window opens but nothing loads ("Backend didn't start"), read
`shell.log` first, then `backend.log`.

## Building

- **Releases come from CI only.** Push a `v*.*.*` tag, and
  `.github/workflows/release.yml` builds the backend (PyInstaller), bundles a
  pinned mpv build, builds and signs the installer, and publishes it with the
  updater manifest. Don't upload locally built installers to a release.
- **Local test build** (dev PC):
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
`HANDOFF.md` for the latest session handoff, `docs/review-2026-11-28.md` for
the improvement backlog, and `AGENTS.md` for working conventions.
