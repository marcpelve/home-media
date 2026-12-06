# home-media - Progress Tracker

Lightweight native Windows media app to replace Kodi.
Design: PLAN.md  ·  Detailed log: STATE.md  ·  Latest handoff: HANDOFF.md  ·  This file: phase checklist.

**All build phases done. Current release: v0.2.3 (2026-12-05, built by CI). Next: update the second PC to v0.2.3 (in-app updater from v0.2.2, or the installer), which also confirms the updater end to end.**

## Phases

- [x] P0a  Backend scaffold (FastAPI + SQLite + /health)
- [x] P0b  Tauri v2 desktop shell
- [x] P1   TMDB metadata (search, title, posters, cache)
- [x] P2   Cocoscrapers source-finding (standalone)
- [x] P3   Torbox debrid resolve + downloads
- [x] P4   mpv playback (JSON-IPC + watch progress)
- [x] P5   Trakt (device flow) - now a one-time history import (see S16 below)
- [x] P6   Frontend (browse, search, detail, picker, playback, settings, keyboard nav)
- [x] P7   Packaging (PyInstaller one-dir sidecar, NSIS installer, signed updater)
- [x] S16  Cloud-storage sync migration (Trakt sync -> Google Drive), P-M0..P-M7

## Releases

- [x] v0.1.0 (2026-11-11) - first GitHub release, NSIS installer only
- [x] v0.2.0 (2026-11-14) - cloud-storage sync; CI built + signed + published
      installer, .sig files, updater zip and latest.json
- [x] v0.2.1 (2026-11-15) - Torbox resolve fix, download path fix, Failed
      downloads UI, Stop-only player with download speed
- [x] v0.2.2 (2026-12-01) - file logging, bundled mpv, survive + recover from
      an expired Drive sign-in, stale-frontend build fix, updater endpoint +
      latest.json format fixed (first release the in-app updater can see)
- [x] v0.2.3 (2026-12-05) - mpv: hardware decoding, opens on the app's monitor,
      Playback setting (exclusive fullscreen default; fullscreen window with
      the copy presentation model); titles keyed by (TMDB id, type) so a movie
      and a show sharing an id no longer overwrite each other (DB migration
      with backup); progress saves from Now Playing and when mpv is closed
      first (PRs #3-#5)

## Cloud-storage sync (PLAN.md S16) - complete

- [x] P-M1 `device` column + idempotent backfill
- [x] P-M2 storage adapter: per-title JSON docs, LocalFolderBackend + DriveBackend
- [x] P-M3 sync engine: LWW pull/push, debounced ProgressPusher, 5-min loop
- [x] P-M4 Drive OAuth + settings API; minimal Sync panel (P-M4f/g)
- [x] P-M4h-k live fixes: root-folder bootstrap, resumable uploads,
      replace-on-update, selective parallel sync (~2s idle), per-title writer lock
- [x] P-M5 one-time Trakt import (ongoing Trakt sync dropped)
- [x] P-M6 cutover verification tests
- [x] P-M7 rollback runbook (PLAN.md S16)

## Offline library + downloads

- [x] Title metadata persisted to `titles` on first sight
- [x] DB-direct `/library` endpoints (no TMDB calls) + Library screen + home row
- [x] Watch / Download toggle in the source picker
- [x] Downloads screen: active (progress, speed, cancel) + Failed (remove, clear all)

## Settings + auth

- [x] TMDB + Torbox keys in-app (validated, stored in the settings table, .env fallback)
- [x] Trakt sign-in + Import from Trakt
- [x] Drive Connect + Sync now + last-sync / pending readout
- [x] Drive sign-in recovery: Reconnect / Disconnect, top-bar Google Drive dot,
      cancel-aware browser callback (PR #2)
- [x] Service-health dots in the top bar, poster-cache readout + clear, update check

## Security

- [x] Secrets gitignored, never logged; backend bound to 127.0.0.1
- [x] Browser-origin allowlist: CORS limited to the Tauri webview + local dev
      origins; requests with a foreign Origin get 403

## Diagnostics + packaging

- [x] Packaged backend + shell log to %LOCALAPPDATA%\HomeMedia\logs (PR #2)
- [x] mpv bundled in the installer (pinned shinchiro build, sha256-checked) (PR #2)
- [x] Frontend assets content-hashed so the webview can't serve stale JS/CSS (PR #2)

## Playback + title identity (v0.2.3)

- [x] mpv: hardware decoding, opens on the app's monitor, fullscreen follows
      the window (PR #3, #5)
- [x] Settings -> Playback: Exclusive fullscreen (default) / Fullscreen
      window (copy presentation model); Kodi comparison measured with
      PresentMon (docs/playback-smoothness.md)
- [x] Titles keyed by (TMDB id, type) with a DB migration + backup; Continue
      Watching uses typed lookups (PR #4)
- [x] Progress saves from Now Playing (detail cache key fix) and when mpv is
      closed first (PR #5)
- [x] Repo cleanup: phase worktrees and merged branches removed; GitHub has
      only main

## Open

- [ ] Clean-machine installer run (needs the user - see STATE.md handoff)
- [ ] Test v0.2.1 downloads end-to-end + failed-downloads UI (HANDOFF.md)
- [ ] Update the second PC to v0.2.3 (in-app updater from v0.2.2); read its
      logs afterwards and reconnect Drive if the amber dot shows
- [ ] Confirm the in-app updater end-to-end (v0.2.2 -> v0.2.3, on the second PC)
- [ ] Publish the Google OAuth consent screen (Testing -> In production) to
      stop the 7-day sign-in expiry
- [ ] Bump the pinned mpv build when shinchiro prunes it (CI fails loudly)
- [ ] Known: intermittent ctypes access violation when seeking during playback
      (mpv.py; likely the missing mpv command lock, docs/review-2026-12-05.md §1.2)
- [ ] Work through docs/review-2026-12-05.md (suggested order at the end)

## Legend

`[x]` done  ·  `[-]` in progress  ·  `[ ]` not started
