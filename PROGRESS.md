# home-media - Progress Tracker

Lightweight native Windows media app to replace Kodi.
Design: PLAN.md  ·  Detailed log: STATE.md  ·  Latest handoff: HANDOFF.md  ·  This file: phase checklist.

**All build phases done. Current release: v0.5.1 (2026-12-25, built by CI). Next: a daily copy of the database and a faster first start of the day (docs/review-2026-12-25-v0.5.1.md), then 0.6.0 (UI/UX improvements, the user picks).**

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
- [x] v0.2.4 (2026-12-05) - fixes from a fresh install on the second PC:
      Torbox sources not yet in the account resolve (and season packs play
      the right episode); a fresh install gets Continue Watching from Drive;
      Continue Watching keeps a show until you're caught up; the Trakt import
      reads Trakt's real history format; the Trakt dot can be dismissed; the
      updater stops the backend before installing (PR #8)
- [x] v0.2.5 (2026-12-05) - context menu on cards (right-click, Menu key,
      hold Enter 1.4 s); unmark watched; Mark watched up to here; Remove from
      Continue Watching (PRs #9, #10)
- [x] v0.2.6 (2026-12-07) - the power button (Sync and quit) works: it
      saves progress, stops mpv, syncs to Drive and closes the app; syncs
      started from the app are logged to backend.log (PRs #13, #14)
- [x] v0.3.0 (2026-12-08) - one-click Play and the source list, languages,
      HDR switching, Settings in categories, backend progress tracking,
      downloads by season, clean and quicker quitting, synced hides, air
      dates, a faster Home; resource gate passed on the HTPC (PRs #16-#22)
- [x] v0.3.1 (2026-12-08) - faster launch (Drive pull in the background),
      a progress bar and check on every poster card (PRs #25, #26)
- [x] v0.4.0 (2026-12-09) - anime seasons and sources (nyaa), faster source
      lists, Download season, rewatch reset, Library progress, the detail
      page's Download / Watched groups and season heading, HDR on the app's
      monitor, a sync fix, faster test builds (PRs #29-#33)
- [x] v0.4.1 (2026-12-09) - review fixes: a download you cancel during a
      season download isn't started again, downloads pause while a source
      lookup runs, no season heading that repeats the show's name,
      Cocoscrapers' warnings no longer logged as errors (PRs #35, #36)
- [x] v0.4.2 (2026-12-10) - Anime tab on Home, Search and Library (with
      Shows / Movies under it); Drive asks only for the files the app
      created (drive.file), and Drive reads allow 15 s with one retry
      (PRs #37-#39)
- [x] v0.4.3 (2026-12-19) - recommendations from TMDB (Because You Watched
      per tab), Trakt import-only; Low spec HDR for HDR on an SDR screen;
      the sync downloads only changed docs; quitting has its own Drive
      budget; the Drive panel's pending count and Sync now refresh; the
      Anime tab survives one failed call; Host check (PRs #41-#43)
- [x] v0.4.4 (2026-12-23) - Recommended for You per tab; Dolby Vision-only
      releases last where they can't play well; the sync doesn't read its own
      pushes again, merges two docs for one title, and keeps the other PC's
      newer changes when pushing (PRs #46, #47)
- [x] v0.4.5 (2026-12-23) - tests on GitHub, build version in About, main.js
      split by area, the fixes from the review before 0.5.0, and Drive
      sign-in without typing a client ID and secret (PRs #48-#52)
- [x] v0.5.0 (2026-12-24) - play next (a button from 88%, a countdown over the
      credits, "Still watching?"), Skip intro and Skip recap from the file's
      chapters, a close button and fades over the video, one pinned mpv
      (20261210), real episode numbers for shows TMDB numbers straight
      through, fixes from a review (PRs #54-#59)
- [x] v0.5.1 (2026-12-25) - Home in half the time on the HTPC; the backend
      comes back when it dies and ends with the app; sync decides row by row
      and writes before it deletes; free space checked before a download;
      unmarking a season or show asks first; the Downloads highlight stays
      put; faster tests; releases signed in a job of their own with a new
      key, exact package versions, Python 3.14 (PRs #61-#63)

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

## Fresh-install fixes + context menu (v0.2.4, v0.2.5)

- [x] Torbox resolve: poll the new torrent by id with bypass_cache, readable
      error reasons, episode picked from season packs (PR #8)
- [x] Drive sync creates titles that have watch progress (fresh install) (PR #8)
- [x] Continue Watching = up next, ordered by when you watched (PR #8)
- [x] Trakt import fixed (2000 items imported on the dev PC) (PR #8)
- [x] Trakt dot dismissable; updater stops the backend before installing (PR #8)
- [x] Context menu + unmark watched + up to here + remove from Continue
      Watching; Mark/Unmark labels follow the selection (PR #9)
- [x] Headless browser test for the context menu
      (desktop/tests/smoke_context_menu.py)
- [x] Dev-PC scripts in the repo: scripts/build-test.bat (test a branch),
      scripts/sync-main.bat (parity + cleanup after a release)

## Quit (v0.2.6)

- [x] Power button: confirm, save progress, stop mpv, sync (15 s cap), quit
      through the quit_app shell command (PR #13)
- [x] backend.log records `sync (quit|manual): pushed=N pulled=N error=...`
- [x] Headless browser test for the quit flow, no backend needed
      (desktop/tests/smoke_quit.py)

## v0.3.0 (planned 2026-12-07, released 2026-12-08; PLAN.md S17, docs/plan-v0.3.0.md)

Before round 1:
- [x] 23 Resource baseline on v0.2.6 (HTPC; docs/perf-baseline.md)

Round 1, foundations (PR: v0.3.0/round-1; tested on the dev PC 2026-12-08):
- [x] 6 Progress tracking in the backend + mpv command lock
- [x] 17 Drive push off the event loop
- [x] 3 Leave Now Playing when an episode ends by itself
- [x] 8 Clean shutdown on every path + stuck-download reset + quit warning
- [x] 18 One sync at a time
- [x] 7 Downloads get a season
- [x] 15 Unique download file names
- [x] 20 Lighter download progress writes
- [x] 16 Failed downloads say why
- [x] Closing pushes only what changed on this PC (no full sync): about
      3 s from X to the backend stopping, was 7-10 s

Round 2, settings + playback flow (PR: v0.3.0/round-2; tested on the dev PC 2026-12-08):
- [x] 21 Browser tests run in build-test.bat
- [x] 12 Settings screen in categories
- [x] 24 Update bubble at startup (fix, amber, version, 12 h re-check)
- [x] 14 Keyboard focus in the source list
- [x] 2 Source cache (30 min, strictly per title)
- [x] 9 Torbox "not cached" expires
- [x] 13 Feedback while a source starts playing
- [x] 1 One-click Play + Play button settings
- [x] 4 Audio/subtitle languages, original audio for non-English titles
- [x] 5 Air dates on episode cards
- [x] 19 12 h TMDB cache for shows still airing
- [x] From testing: "Download" in the card menus (top source, like Play);
      Left/Right between Cancel and Refresh in the source list; Settings
      Left/Right move between cards, Up/Down within one; language lists work
      like the season selector; long paths wrap

Round 3 (PR: v0.3.0/round-3; tested on the dev PC 2026-12-08):
- [x] 10 Faster Home load (measured: cold 2.4x as fast, warm faster too)
- [x] 22 Sync "Remove from Continue Watching"
- [x] 11 HDR: checked on the dev PC; the app now switches the display to HDR
      for HDR videos and back afterwards, like Kodi (Settings > Playback > HDR)
- [x] 23 Resource check on the 0.3.0 release candidate: passed (memory -5% to
      +7%, CPU -0.9 to +1.6 points; docs/perf-baseline.md)
Later (not 0.3.0):
- [ ] measure.ps1: record download speed next to CPU, so item 20's effect can
      be compared (the 0.3.0 run used more CPU, at an unknown speed)
- [x] HDR: switch before the first frame (load paused, switch, wait 1.75 s,
      then play), so the black while the display changes mode isn't mid-film
      (review §8)

## v0.4.0 (planned 2026-12-08, released 2026-12-09; docs/plan-v0.4.0.md, PLAN.md S18)

Round 1, anime seasons (PR #29; tested on the dev PC 2026-12-09):
- [x] Season layouts from TMDB's "Seasons" episode groups, display only
      (storage stays in TMDB numbering); real numbers everywhere
- [x] Layout choice per show, synced (season_layout in the title doc)
- [x] Downloads named by the real numbers (display_season/display_episode)
- [x] Detail page moved to desktop/src/detail.js; review §6 and §9

Round 2, anime sources (PR #30; tested on the dev PC 2026-12-09):
- [x] nyaa next to Cocoscrapers, by real season and absolute number
- [x] Pack file picking by every numbering; no wrong episode from a pack
- [x] Tags (Dual Audio, Dub, Season Pack, EN Subs) and ranking by language
- [x] Faster lists: bitcq, mediafusion and Cocoscrapers' nyaa off, 5 s
      scrape limit, one batched TorBox cached check
- [x] HDR switches the app's monitor; full subtitles over Signs & Songs

Round 3 (PR #31; tested on the dev PC 2026-12-09):
- [x] Rewatching resets progress after 2 minutes
- [x] Library cards show progress
- [x] Download season (backend job, two at a time, one retry pass)
- [x] Download / Watched groups; no Mark episode button; 250 ms hover rest
- [x] Season name heading (when the name says more than "Season N")
- [x] Faster test builds (skip unchanged parts, parallel browser tests)

Sync fix (PR #32): one failed Drive read no longer pushes titles nobody
read. Seen working on the dev PC 2026-12-10 (four timed-out titles
weren't pushed); progress reaching the HTPC is checked once it reconnects.

## v0.4.1 and v0.4.2 (2026-12-09 and 2026-12-10; docs/plan-v0.4.2.md, PLAN.md S19)

v0.4.1 (PR #35; tested on the dev PC 2026-12-09), review 2026-12-09:
- [x] §1 a cancelled or removed download in a season download stays stopped
- [x] §2 downloads pause during a source lookup (at most 15 s)
- [x] §3 no season heading that repeats the show's name
- [x] §5 Cocoscrapers' SyntaxWarnings ignored
- [ ] §4 HTTP 400 on a just-added torrent: waiting for its logged body

v0.4.2 (PRs #37, #38; tested on the dev PC 2026-12-10):
- [x] Anime tab: All / Movies / TV / Anime on Home, Search and Library;
      All / Shows / Movies under Anime; each screen remembers its tab
- [x] Home's Anime rows (GET /tmdb/anime): airing, popular, new, top rated
- [x] Google OAuth app published; home page, privacy policy and terms on
      GitHub Pages (gh-pages)
- [x] Drive scope narrowed to drive.file (no Google verification needed);
      reconnecting reuses the HomeMedia folder
- [x] Drive reads: 15 s timeout, one retry

## v0.4.3 (planned 2026-12-10, released 2026-12-19; docs/plan-v0.4.3.md, PLAN.md S20)

Round 1 (PR #42; tested on the dev PC 2026-12-19, Low spec only in mpv's
console on the HTPC):
- [x] Recommended for You and Because You Watched X from TMDB, the last
      two rows on Home (and on the Anime tab)
- [x] From testing: Because You Watched per tab (the last title of that kind)
- [x] Trakt import-only: no top-bar dot, no Trakt recommendations
- [x] Review 2026-12-10 §1: quitting has its own short Drive budget
- [x] Sync reads only the Drive docs that changed
- [x] Review 2026-12-10 §2: one failed TMDB call no longer empties the
      Anime tab
- [x] Review 2026-12-10 §5: Library offline lookup for shows
- [x] Host check (DNS rebinding)
- [x] From testing: Low spec HDR (Settings > Playback > HDR > On an SDR
      screen) with the late-frame fallback
- [x] Low spec in the app on the HTPC (review 2026-12-19 §3): tested with
      the release (2026-12-22 and 23)

Also in the release: the Drive panel's pending count and Sync now refresh
(PR #41, tested on the dev PC 2026-12-19).

## Next
- [x] HTPC on 0.4.2 and reconnected (2026-12-10)
- [x] 0.5.0: play next and skip intro (mpv Lua buttons, auto-play on with a
      10 s countdown, "Still watching?" after 2 episodes, HDR kept between
      HDR files)
- [x] 0.4.5, moved up from 0.6.0 (2026-12-23): tests in GitHub Actions
      (PR #48), build version in Settings > About (PR #49), main.js split
      by area (PR #50). Released with the review fixes and the built-in
      Google client (PR #51)
- [x] HTPC on 0.4.5; Low spec then SDR without closing mpv; the button test
      for 0.5.0 (review 2026-12-23 §1)
- [ ] Skip intro in a real episode: the user reports when a file names its
      intro
- [ ] A daily copy of the database with automatic restore, and Home from
      saved answers on the first start of the day (review 2026-12-25 §1, §2)
- [ ] 0.6.0: UI/UX improvements. Decided: 2 px more on all text. The rest is
      the user's pick (docs/review-2026-12-24-v0.5.0.md)

## Open

- [ ] Clean-machine installer run (needs the user - see STATE.md handoff)
- [ ] Test v0.2.1 downloads end-to-end + failed-downloads UI (HANDOFF.md)
- [x] HTPC on the official 0.3.0; HDR switching works on the TV too (2026-12-08)
- [x] Publish the Google OAuth consent screen (Testing -> In production) to
      stop the 7-day sign-in expiry (2026-12-10, with drive.file)
- [x] mpv 20261210, compared with 20261111 on both PCs (2026-12-24)
- [ ] Known: intermittent ctypes access violation when seeking during playback
      (mpv.py). v0.3.0 added the mpv command lock (round 1), the likely
      cause; recheck and close if it doesn't come back
- [x] Check the sync fix (PR #32) on the dev PC (2026-12-10)
- [x] Progress syncs between the dev PC and the HTPC again (2026-12-10:
      the dev PC pulled 121 rows from the HTPC)
- [ ] Older review items (docs/review-*.md)
- [x] Review 2026-12-19: For You per tab (§1), record our own pushes'
      Drive version (§2): done in 0.4.4
- [x] Review 2026-12-23: releases wait for the tests (§2), a new install
      without a TMDB key (§3): done in 0.5.0
- [x] Review 2026-12-24: the Downloads highlight, and most of the port check:
      done in 0.5.1
- [ ] Review 2026-12-25 (docs/review-2026-12-25-v0.5.1.md): the database copy,
      the first start of the day, the Drive folder, TorBox's 404 warnings

## Legend

`[x]` done  ·  `[-]` in progress  ·  `[ ]` not started
