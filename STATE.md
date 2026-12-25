# STATE.md - home-media

Goal: build a lightweight native Windows media app to replace Kodi.
Full design: PLAN.md. This file tracks multi-session progress.

## Done
- (2026-11-08) Design plan written (PLAN.md), grounded in TMDB/Trakt/Torbox docs.
- (2026-11-08) Repo initialized (branch main). Secrets stored in backend/.env,
  gitignored and verified ignored (git check-ignore + status).
- (2026-11-08) P0 split into P0a (backend scaffold) + P0b (Tauri shell).
- (2026-11-08) P0a: backend scaffold merged to main (commit 761f0da). FastAPI
  /health, .env loader (secrets never logged), 8-table SQLite schema created on
  startup via lifespan, mpv JSON-IPC stub (lands P3), requirements.txt. 3 pytest
  tests pass; /health returns 200; data/home_media.db created on boot.
- (2026-11-08) P0b: Tauri v2 desktop shell merged to main (commit 0d64271).
  Tauri app in desktop/ (vanilla frontend): a minimal shell that probes
  http://127.0.0.1:8790/health and shows backend status, plus Rust entry points
  and tauri.conf.json. Frontend builds to dist/; Rust side compiles (cargo
  build, dev profile, 13 MB desktop.exe). Added icon.ico (Tauri on Windows
  requires it for the resource file) and fixed .gitignore for desktop/target.
- (2026-11-08) P1: TMDB metadata merged to main (commit e0778ac). TmdbClient
  (Bearer auth, SQLite cache with day-level TTLs, in-flight de-dupe, poster
  poster disk-caching) + /tmdb router (search, home, categories, title, reviews,
  poster). Added tmdb_cache table and 7 MockTransport tests (no real API).
  All 11 tests pass.
- (2026-11-08) P2: Cocoscrapers standalone merged to main (commit 3199a14).
  Vendored the full Cocoscrapers package UNTOUCHED into
  backend/app/coco/cocoscrapers/ (64 .py). kodi_stub.py fakes xbmc/xbmcgui/
  xbmcaddon/xbmcvfs (pre-seeds all provider.* settings to 'true', in-memory
  window property, writable profile dir) PLUS a urllib3 DEFAULT_CIPHERS shim
  (cfscrape breaks on 3.14's modern urllib3). coco_driver.py builds the real
  data dict, calls every enabled source, dedupes by hash (case-normalized),
  ranks by quality>seeders>size, and is defensive about None/non-dict/numeric
  results. POST /sources/{tmdb_id} router fetches TMDB details then scrapes
  via asyncio.to_thread. 35 new tests (46 total pass). Real no-Kodi e2e: The
  Matrix 1999 -> 192 ranked sources, Breaking Bad S01E01 -> 84.
- (2026-11-08) P3: Torbox debrid resolve + downloads merged to main (commit
  f5cf360). TorboxClient (checkcached/mylist/requestdl/createtorrent,
  debrid_state SQLite cache, Bearer auth) + DownloadManager (async Range-
  resumed downloads, progress tracking, resume header) + /sources/resolve and
  /downloads routers, wired into the lifespan. 15 new tests (61 total pass).
  Real e2e: known-cached CIA S01E12 hash -> resolve -> real CDN URL -> two
  5 MB Range chunks (206: 5242880 then 10485760 bytes). Delegation to opencode
  was abandoned (two runs produced zero files); implemented directly.
- (2026-11-08) P4: mpv playback merged to main (commit 2a4d691). MpvClient
  (mpv JSON-IPC over a Windows named pipe: ctypes CreateFileW, overlapped
  ReadFile for timeouts, request_id matching with unsolicited-event
  buffering) + watch.py (local watch_progress upsert/get, source of truth) +
  /play router (play/pause/resume/seek/position/stop, sync endpoints run in
  the worker pool). Transport seam: MpvClient(transport=...) so unit tests use
  an in-memory transport; e2e drives a real mpv binary. 14 new tests (66 total
  pass). Real e2e: spawn mpv --idle, load a 12s test file, mpv answers during
  playback, progress persists. Known limitation: seeking during active
  playback triggers an intermittent Windows ctypes access violation in the
  overlapped pipe read (needs a native debugger to root-cause); not exercised
  in e2e.
- (2026-11-08) P5: Trakt (Device Code Flow + local tracking fallback) on branch
  trakt. TraktClient (Device Code Flow with PKCE - exo is a public client with
  no secret - plus Token Refresh Rotation), token storage in the settings
  table, graceful degradation when unauthenticated/offline, /trakt router
  (auth, status, sync) and sync.py (push local progress, pull Trakt activity,
  merge with local as source of truth: max position, union of completed). Easy
  sign-in CLI (backend/trakt_auth.py). 18/18 trakt tests pass; verified live.
- (2026-11-09) P6 in progress: frontend home screen. Added CORS middleware to
  main.py (the webview fetches the API cross-origin) and a /watch router
  (Continue Watching: local watch_progress rows enriched with cached TMDB
  metadata). Built the desktop home screen in vanilla JS (no bundler):
  Continue Watching row (with progress bars), Trending row (/tmdb/home),
  debounced search (movies + TV), and a title detail view with a Play button
  wired to sources -> resolve -> play. Verified in a real browser: home
  renders 20 trending cards, search "matrix" returns 30 results, detail shows
  The Matrix with overview + Play, Continue Watching shows a progress bar at
  the correct percentage. Also fixed /sources to read imdb_id from the
  the top-level TMDB title object (it was looking in external_ids).
- (2026-11-09) P6 continued: source picker, now-playing view, and 10-foot
  keyboard navigation (commit 4ef77b7). Built the source picker overlay
  (quality/size/seeders/provider rows with 4K/HD badges) and a now-playing
  view (position polling via /play/position; pause/resume/seek/stop). Added a
  focus-based keyboard layer for home-theatre use (small bluetooth keyboard):
  one focused item at a time, Left/Right within a row, Up/Down between rows,
  Enter/Space activates, Esc goes back, "/" focuses search; a .focused ring
  marks the current item and a hint bar shows the controls. Fixed a picker bug
  where the panel was built but never attached to the overlay (rows never
  rendered). Browser-verified: home/search/detail/picker all navigate by
  keyboard; source rows render and step with Up/Down. E2E playback is blocked
  on a real Torbox API key (resolve is API-gated; the scrape itself works).
- (2026-11-09) P6 continued: search UX + real back navigation (commit 25a3b40).
  Search results are now a vertical CSS grid (auto-fill/minmax) with category
  tabs (All/Movies/TV) at the top instead of one horizontal row per category;
  tabs filter the already-fetched results in memory (no extra network calls).
  Added a lightweight history back-stack using native pushState/popstate plus a
  small bounded in-memory data cache, so Back returns to the previous screen
  and scroll position (search -> show -> back returns to the search, not home)
  rather than always going home. The logo is now a clickable home button, and a
  back arrow appears in the top bar on non-home views. Keyboard nav now handles
  the grid 2D (Left/Right across a visual row, Up/Down between rows).
  Browser-verified: grid + tabs, category filtering (10+20=30), card -> detail
  -> Back -> search -> Esc -> home, and 2D grid arrow movement. Kept light:
  CSS grid (no JS layout), lazy poster images, in-memory data cache, native
  history API - no framework.
- (2026-11-09) P6 continued: Trakt sign-in / sync panel (commits 16e68b2,
  f9c7b32). Added a settings view reachable from a gear button in the top bar
  or the s key: shows Trakt auth status, the device-code sign-in flow (user
  code + activate link + polling), and a sync trigger. Backend: /trakt/status
  self-heals a stored "unknown" username by re-fetching /users/me; the sync
  pull now uses /users/{u}/history (history:read) instead of /progress/watched
  + /movies/watched, which need the scrobble:post scope the exo app lacks. Per-
  source errors are collected so one 403/405 no longer aborts the whole sync.
  85 backend tests pass; browser-verified the panel shows the connected user
  and a clean sync result.
- (2026-11-09) P7 packaging: one-dir sidecar + startup grace + installers.
  Migrated the PyInstaller backend from one-file to one-dir (fast startup,
  ~0s cold boot vs ~35s of extraction). The Tauri app now bundles the whole
  `resources/home-media/` folder (bundle.resources) and spawns the sidecar
  from resource_dir(); a dual-path spawn handles Tauri's folder layout. Built
  the MSI + NSIS installers. Added a frontend startup grace: the webview
  polls /health every 750ms with a "Starting" state and a Retry button, so a
  slower sidecar boot no longer shows a dead-end error. Committed across
  d3b579c (installer), 02f89d1 (one-dir), 83ed81f (startup grace).
- (2026-11-09) Offline library: browse + play downloaded content with no
  internet. Phase A: /tmdb/title now upserts durable metadata into the
  `titles` table on first sight. Phase B: new DB-direct /library and
  /library/file endpoints build the browsable library straight from
  downloads + watch_progress + titles (no TMDB calls), plus a library.py
  service. Phase C: a frontend Library screen (grid of cards -> title detail
  -> episode list with Play wired to POST /play). Phase D: a home "My
  Library" row via Promise.allSettled so one failed source never blocks the
  others. Phase E: empty/error states and honest episode labels. 3 new pytest
  tests (88 total pass); browser-verified the home row, library grid,
  title/episode view, and local playback (mpv launches with the file).
- (2026-11-10) P7 packaging finished (as far as possible without the user).
  Found the prior one-dir backend + MSI/NSIS installers were STALE: built
  Nov 9 04:11, before the offline library (routers/collection.py `/library`),
  the main.py router wiring, and the latest watch/library changes landed - the
  running exe 404'd on /library because of it. Rebuilt the one-dir backend
  (backend.spec, PyInstaller) and re-ran the Tauri MSI+NSIS build from current
  sources (Rust compiled in ~32s, mostly cached). Fixed a stale TMDB search
  test fixture (SEARCH_MOVIE/SEARCH_TV lacked a `popularity` field, so the
  popularity>=1.0 filter from commit b624424 dropped them and
  test_search_endpoint_shape failed); 111 tests now pass. Local clean-machine
  verification: fresh bundle boots in ~1s, /health ok, /library returns
  {"titles":[]} (offline route now present), /trakt/status degrades gracefully
  (no .env); NSIS confirmed to embed the fresh sidecar
  (resources/home-media/home-media.exe, exact byte match). Rust sidecar
  spawn (dual-path resource_dir) + kill-on-close present; frontend
  startup-grace (poll /health 750ms, 20s timeout, Starting/Retry) present.
  Remaining: clean-machine installer run (needs the user - handoff below).
- (2026-11-10) Fixed a windowed-build crash the local dev/test path never hit:
  on a clean machine the frozen one-dir exe (console=False) crashed at boot
  with `AttributeError: 'NoneType' object has no attribute 'isatty'` ->
  `ValueError: Unable to configure formatter 'default'`. Root cause: a windowed
  PyInstaller build leaves sys.stdout/sys.stderr as None, and uvicorn's default
  logging formatter calls .isatty() on them during configure_logging. The prior
  local verification ran the dev venv python (sys.stdout set), so it masked the
  bug. Fix: guard sys.stdout/sys.stderr -> os.devnull before `import uvicorn` in
  backend/server.py (no-op in console/dev mode). Rebuilt the one-dir backend +
  Tauri MSI+NSIS from current sources and verified the frozen windowed exe
  itself now boots: binds :8790, /health -> ok, /library -> {"titles":[]}. The
  clean-machine handoff below now applies to these fresh installers (NSIS/MSI
  Nov 10 14:10; sidecar byte-matched to the fixed exe).
- (2026-11-10) In-app auth for TMDB + Torbox (extends the Trakt settings
  pattern; no kanban task, direct implementation). Both clients now store
  their API key in the settings table with the .env value as fallback:
  `set_key`/`get_key`/`clear_key`/`_effective_key`/`is_configured`/`validate`
  on TmdbClient + TorboxClient. Requests send the effective key as a per-
  request Bearer header, so a key saved in-app takes effect immediately (no
  restart). New endpoints: GET /tmdb/status, POST /tmdb/auth (validate +
  store; 401 on a bad key, 400 on empty), DELETE /tmdb/auth; and GET
  /sources/status, POST /sources/auth, DELETE /sources/auth. Frontend: the
  settings view now renders TMDB + Torbox panels (key input + Save + "get a
  key" link when unconfigured; "Connected" + Remove when configured) plus a
  .key-input style. Keys are validated against the live API before storing
  (TMDB GET /configuration, Torbox GET /v1/api/torrents/mylist) and never
  logged; the API is 127.0.0.1-only. Settings-table key overrides the .env
  key (precedence). 12 new tests (123 total pass).
- (2026-11-10) Fixed the mouse hover/scroll feedback loop on the home rows
  and the episode grid (Kodi-style pointer-moved discriminator). Hovering a
  card moves focus + scrolls it into view, but that scroll left a different
  card under the stationary cursor, whose mouseenter re-focused and re-scrolled,
  chaining into a jitter loop. Added a pointerMoved flag (set on mousemove,
  cleared on each focus change) plus a 120ms scroll lock armed in setFocus /
  after the episode card.focus(). The card mouseenter handler now ignores
  hovers with no physical pointer move or within the lock, so scroll-induced
  re-hovers no longer change focus/scroll; a real mouse move still drives
  hover-to-navigate. Scoped to main.js (home rows + episode cards).
  Browser-verified both: real move -> focus/select, scroll-induced hover ->
  ignored, re-armed move -> focus/select.
- (2026-11-10) Service health UI: TMDB data endpoints return 503 "TMDB not
  configured" (not a raw 500) when no token is set. Top-bar status cluster
  shows one amber dot per unconfigured service (empty when all healthy);
  pure-CSS hover tooltip carries the message + an "Open Settings" button that
  jumps to the relevant panel. Home shows a contextual "set your TMDB key"
  note when TMDB is unconfigured. Refresh hooks on key save/remove + Trakt
  sign-in/out. 1 new test (124 total pass). Browser-verified the dot render
  + hidden-by-default tooltip.
- (2026-11-10) Service health dots slow-blink (commit 77d0064): a 2.4s
  ease-in-out opacity pulse on .svc-dot draws the eye to a problem service;
  the animation pauses on hover so the tooltip reads cleanly, and is disabled
  under prefers-reduced-motion.
- (2026-11-12) Sources working again + piratebay fix. The "no sources for
  every title" blocker was a transient window, not a code or network fault:
  the recent Cloudflare flip walled 1337x.to (confirmed a *managed* challenge
  - even curl_cffi with full Chrome/Safari/Firefox browser impersonation gets
  403 "Just a moment" from this IP), and the other trackers were flaky in the
  same window. Now the working providers are reachable: torrentio, kickass2,
  torrentdownload, knaben, bitcq all return results. Real e2e via POST
  /sources: Interstellar (157336) -> 102 sources, Shawshank (278) -> 53, all
  4K/DV/HDR, most cached=True on Torbox. Fixed a real bug in the vendored
  piratebay.py: a redundant local `from cocoscrapers.modules import log_utils`
  inside sources() shadowed the module-level import, so log_utils was unbound
  on the 200-response path and the trailing stats log raised
  UnboundLocalError, killing the whole provider (0 results). Removed the local
  import (commit 88b0242); piratebay now returns 80 sources for Interstellar.
  Bumped to 0.1.7.
- (2026-11-12) Continue Watching: one card per show, resume at the first
  unwatched episode. `GET /watch` (routers/library.py `watch_list`) now groups
  watch_progress rows by title: a TV show with several episodes in progress
  yields a single card whose resume target is the first (lowest season, then
  episode) not-yet-completed episode, and a show/movie whose started items are
  all complete drops out of the row entirely. The frontend (desktop/src/main.js)
  passes the card's resume season/episode through navPush -> openDetail so
  clicking the card opens that episode directly instead of re-deriving the
  most-recent one. Added test_watch_list_groups_by_show. Also fixed a
  pre-existing test bug in test_trakt.py (device-flow mock parsed JSON, but the
  client sends form-encoded bodies). 136 tests pass. Commits e14bc80 + 0cfaeaa.
- (2026-11-12) Sources in the FROZEN exe: bundle the coco tree as on-disk data
  so walk_packages finds the sources. The "no sources available" in the built
  app was NOT a Cloudflare window (the dev venv returned 96+33 results at the
  same time). Root cause: cocoscrapers.sources() discovers its per-source
  modules at runtime via walk_packages() — a FILESYSTEM walk of
  sources_cocoscrapers. When the package was bundled as PYZ modules
  (compressed in the archive, not on disk), walk_packages found none, so every
  source came back "disabled" and /sources returned 0 in the frozen exe while
  the dev venv (source tree on disk) worked. Fix in backend.spec: bundle the
  coco tree as ON-DISK data files (datas=[(app/coco/cocoscrapers,
  "cocoscrapers")], excludes=["cocoscrapers"]) so walk_packages can see the
  modules, and add xml.dom.minidom to hiddenimports (on-disk files are not
  statically analyzed, so the coco tree's stdlib imports must be listed
  explicitly). Rebuilt the one-dir backend (POST /sources/157336 -> 103
  results with Torbox cached flags) and the full Tauri app. Commit 9095fcf.
- (2026-11-13) P-M1 (Trakt -> cloud-storage sync migration, PLAN.md S16):
  schema retrofit. Added a nullable `device` column to `titles` and
  `watch_progress`: in `_SCHEMA` for fresh DBs, plus an idempotent
  `_migrate_device_column` called from `init_db` that, on a legacy DB, ALTERs
  the column in on the transition only (PRAGMA table_info check) and
  backfills the pre-existing NULL rows — device from `settings.device_id`
  (fallback `'default'`) and `updated_at` stamped to the migration baseline
  (clean cutover point for the first cloud push). Rows already carrying a
  device are never touched, and re-running init never re-stamps. 4 new tests
  (fresh schema, legacy migrate+backfill, settings device_id honored,
  idempotency). 140 tests pass. Commit 08b4dda.

- (2026-11-13) P-M2 (Trakt -> cloud-storage sync migration, PLAN.md S16):
  storage adapter. `backend/app/storage.py`: versioned per-title JSON doc
  (`build_doc`, `DOC_VERSION=1`, canonical UTC "Z" `updated_at` for LWW
  lexicographic compare), `make_key`/`parse_key` (`"movie:603"`),
  `StorageBackend` ABC (list/read/write/delete), `LocalFolderBackend`
  (root/movies|shows/{tmdb_id}.json, atomic tmp+os.replace writes), and
  `create_backend(settings)` factory (local now; drive in P-M2b).
  `DriveBackend`: Google Drive API v3 behind the same interface — root
  folder with movies/ + shows/ subfolders (folder-id cache), stateless
  name-based file search, multipart create/update, alt=media reads, 4xx/5xx
  -> RuntimeError. Two opencode runs (local model output budget): b3fc6c6
  (core + LocalFolder + 11 tests), 5a3fe05 (Drive + in-memory-Drive
  MockTransport tests, 7 tests). 158 tests pass.

- (2026-11-13) P-M3 (Trakt -> cloud-storage sync migration, PLAN.md S16):
  sync engine. `backend/app/sync.py` cloud section: `normalize_ts` (doc
  "…Z" and SQLite forms -> one comparable UTC shape), `build_title_doc`,
  `push_title` (title row + all watch rows -> doc -> backend), `pull`
  (per-title LWW merge; strictly-newer `updated_at` wins, winner's
  updated_at stored VERBATIM to preserve provenance; local catalog
  authoritative for title existence -- changed 2026-12-05: a doc with watch
  progress now creates its title; per-title error isolation),
  `sync_all_cloud` (pull + full push, never raises), `record_sync_status` /
  `pending_push_count` (new `sync_status` table in db.py), `push_key_for`,
  and `ProgressPusher` (debounced per-title push; loop captured at init +
  `call_soon_threadsafe` because sync endpoints run in FastAPI's thread
  pool; flush on shutdown). Trakt functions marked DEPRECATED (retained for
  P-M5 import, not removed). New `routers/sync.py`: POST /sync, GET
  /sync/status. Play + library progress endpoints schedule the pusher.
  main.py lifespan: cloud backend + pusher + 5-min cloud sync loop, all
  gated on `sync_mode` being configured. Two opencode runs: 3e525a6 (engine
  + 9 tests), b663b87 (pusher + loop + 4 tests). 171 tests pass.

- (2026-11-13) P-M4 (Trakt -> cloud-storage sync migration, PLAN.md S16):
  OAuth connect + settings. `backend/app/drive_auth.py`: browser OAuth flow
  (start_connect -> authorize URL + state in settings; complete_connect
  validates state via compare_digest, exchanges the code, stores
  access/refresh/expiry; refresh_token with 60s skew and rotated-refresh
  handling) and `make_cloud_backend(db_path)` — builds the storage backend
  from settings, refreshing an expired access token first, returning None
  when Drive is not connected; every sync op gets a valid token (cached
  access tokens expire ~1h). New `routers/drive.py`: POST /drive/connect
  (browser URL), GET /drive/callback (stores tokens, "connected" page),
  GET /drive/status. New `routers/settings.py`: GET/PUT /settings with a
  whitelisted key set (storage_backend, storage_local_root, device_id,
  drive_client_id/secret, drive_root_folder_id); tokens are only writable
  by the OAuth flow. routers/sync.py now uses make_cloud_backend and the
  factory key is `storage_backend` (fixed the P-M3 `sync_mode` naming slip).
  main.py: fresh-token factory in the lifespan (startup pull best-effort,
  fresh backend per 5-min loop iteration, pusher always constructed with
  the factory). ProgressPusher reworked to take a backend factory; its
  `_set_timer` now cancels the predecessor when two schedule() calls queue
  callbacks before the loop runs (race that double-wrote a title doc —
  exposed by the new tests). Device stamping: upsert_progress /
  upsert_complete stamp `device` on INSERT and UPDATE; upsert_title INSERT
  only (LWW owns device for existing titles). db.py `_migrate_default_device`
  (idempotent, in init_db): one-time backfill of 'default'/NULL rows to the
  configured device_id in both tables. Two opencode runs: 0afa7cc (OAuth +
  settings + 11 tests), 3c45574 (wiring + stamping + 7 tests). 189 tests
  pass.

- (2026-11-13) P-M5 (Trakt -> cloud-storage sync migration, PLAN.md S16):
  one-time Trakt import; ongoing Trakt sync dropped. `trakt.py`:
  `get_all_history()` (paginated /users/{u}/history, 100/page, stops on a
  short page); `mark_watched` removed. `sync.py`: the deprecated section
  (`_record_sync`, `_scrobble_node`, `push_progress`, `pull_progress`,
  `sync_all`) replaced by `import_from_trakt(client, db_path)`: full
  history -> dedupe replays (max played_at per (tmdb_id, season, episode))
  -> minimal titles row for unknown titles (never overwrites) ->
  watch_progress completed=1, completed_at=played_at verbatim, device
  stamped, updated_at=now (import time, so cloud sync propagates it);
  LWW-safe (a strictly-newer local row is never downgraded — normalize_ts
  compare); per-item errors collected, never aborting. Records
  trakt_last_import_at/_count in settings. `routers/trakt.py`:
  POST /trakt/sync removed; POST /trakt/import added (401 unauthed);
  GET /trakt/status now reports last_import from settings (the legacy
  trakt_sync table stays in db.py, unused). main.py: TRAKT_SYNC_INTERVAL_S,
  do_trakt_sync, _trakt_sync_loop and the sync_task gone; app.state.trakt
  stays (import + auth + recommendations). desktop/src/main.js: Trakt panel
  "Sync now" -> "Import from Trakt" (POST /trakt/import, shows imported
  count); the fire-and-forget /trakt/sync call removed. Tests: 7 obsolete
  trakt-sync tests + 2 do_trakt_sync tests removed, 11 import tests added
  (pagination, movie/episode mapping, dedupe, both LWW directions,
  idempotency, route 401/200, status). One opencode run: f752580. 191 tests
  pass.

- (2026-11-13) P-M6 (Trakt -> cloud-storage sync migration, PLAN.md S16):
  cutover + verification. Live DB verified intact post-schema:
  C:\Users\marcp\AppData\Local\HomeMedia\home_media.db (the installed app's
  DB — NOT the repo-root data/home_media.db, which is a 3-title dev copy)
  has 29 titles + 47 watch_progress rows, zero NULL device/updated_at, all
  device='default'. (The sync_status table doesn't exist there yet — it is
  created by init_db on the next app start from a P-M3+ build; additive.)
  New tests/test_cutover.py (2 tests): offline writes persist (upsert_progress
  / upsert_complete with zero cloud involvement; a ProgressPusher with a
  None-factory survives schedule+flush; then sync_all_cloud pushes both rows
  and the LocalFolder docs carry the state) and import->cloud (mocked Trakt
  import lands a title + completed row; the cloud sync pushes it; the doc's
  completed_at is the played_at string verbatim). The two-machine round-trip
  was already covered by test_sync_cloud.py::test_sync_all_cloud_converges_
  two_devices (real LocalFolderBackend) — not duplicated. One opencode run:
  14ec160. 193 tests pass.

- (2026-11-13) P-M7 (Trakt -> cloud-storage sync migration, PLAN.md S16):
  rollback / safety, doc-only. PLAN.md S16 status flipped to COMPLETE and
  the P-M7 placeholder became a runbook: safety properties (schema
  additive, cloud failures never touch the local DB, Trakt import kept +
  old sync code recoverable from git) and three rollback levels —
  L1 set storage_backend='local' (Drive off, local-folder snapshot
  continues), L2 L1 + delete Drive credentials, L3 `git revert f752580`
  (restore ongoing Trakt sync, only if the scrobble scope opens). Phase
  commit table appended. S16 is now fully executed.

- (2026-11-13) P-M4f (follow-up found during local build/test): the executed
  P-M4 was backend-only — the Settings UI its plan scoped ("backend
  selection, device id, Drive Connect, sync status") was never built. Added
  the Sync settings panel (device ID, backend select, Drive client id/secret,
  Connect Drive via openExternal + /drive/status polling up to 120s, Sync
  now, last-sync + pending readout) and fixed the doubled route paths
  (prefix + decorator): /settings/settings -> /settings, /sync/sync ->
  /sync, /sync/sync/status -> /sync/status. Nothing consumed the old paths.
  One opencode run: 9e5412f. 193 tests pass.

- (2026-11-14) P-M4g (panel simplification per user critique): the P-M4f
  panel was "horrifically ugly / over complicated". New minimal panel:
  read-only `Device:` line (device_id now defaults to the Windows username
  — `USERNAME` env, else 'default' — in watch.py/library.py `_device_id`),
  no backend select (auto selection in drive_auth.effective_backend:
  explicit storage_backend wins as the rollback lever, else 'drive' when
  tokens present, 'local' otherwise; /settings view + /sync/status report
  the effective value), Connect Drive button, and the credential fields
  (client id/secret) shown only until drive_client_id is set, with a
  hoverable "?" info icon (CSS .info-tip tooltip) explaining where the
  Google Cloud credentials come from. Sync now + last-sync/pending
  readout kept. One opencode run: c793a28; follow-up 84ed496 makes the
  view report the effective device id too. 201 tests pass.
- (2026-11-14) P-M4h (post-connection fixes, direct patches):
  (a) connect-flow stuck state — while the browser OAuth is in flight the
  Connect Drive button is disabled with a "cancel" link; cancel/timeout
  re-render the panel clean so retrying is one click (no Refresh button).
  (b) "sync not configured" after connecting — ROOT CAUSE: nothing ever
  created the P-M0 sync root. complete_connect only stored tokens, but
  DriveBackend requires drive_root_folder_id (My Drive/HomeMedia with
  movies/ + shows/), so create_backend KeyError'd -> make_cloud_backend
  None. Fix: drive_auth.bootstrap_drive_root finds/creates the folder
  tree and stores the id; called from complete_connect (rolls the tokens
  back on API failure) AND lazily from make_cloud_backend for connections
  made before this existed, so no re-authorize is needed. 204 tests pass
  (3 new complete_connect bootstrap tests + 1 lazy-bootstrap test,
  shared _make_oauth_drive_handler mock).
- (2026-11-14) P-M4i (Drive upload fixes, found during live end-to-end
  sync, direct patches): three successive failures, each verified live
  against the real Drive account before the fix.
  (a) `400 Parse Error` on every title push — file CONTENT must go to the
  upload endpoint `https://www.googleapis.com/upload/drive/v3/files`,
  never the metadata `drive/v3` (which can't parse multipart). Split
  DriveBackend into `client` (metadata) + `upload_client` (uploads).
  (b) Multipart media part silently dropped — every multipart variant
  (form-data, related with/without Content-Disposition, base64) created
  size-0 files on this network (confirmed curl AND httpx, so not a
  client bug); media-only and the resumable protocol work. Switched
  writes to the resumable protocol: POST/PUT metadata with
  `?uploadType=resumable` -> `Location` session URL -> PUT raw media.
  (c) `PUT /files/{id}` (plain and resumable) on the upload host is
  unroutable here (HTML 404, curl-confirmed) — in-place content updates
  are impossible. Updates now REPLACE: delete old file, create the new
  version. Safe because the sync pushes every local title each run
  (self-healing) and lookup is name-based (id swap invisible).
  Commits: 5589cf9, 966a0db, b193f93. 205 tests pass. Live result:
  sync {pushed: 30, pulled: 0, error: null}, Drive files contain valid
  JSON docs.
- (2026-11-14) P-M4j (sync speed, opencode run in worktree
  home-media-pmj, branch pmj/sync-speed): sync took ~70s for 30 titles
  (measured per-call: search 0.28s, media read 0.26s, delete 0.48s,
  session open 0.36s, complete 1.00s; fully sequential loop, every sync
  re-pushed ALL titles). Three fixes:
  (a) DriveBackend._files_cache + _list_subfolder: one listing request per
  subfolder per instance (double-checked under a lock, paginated) instead
  of a per-title Drive search; write_title/delete_title invalidate the
  cache (replace-on-update changes the file id -> stale entry would 404).
  (b) pull() reads all remote docs in parallel (ThreadPoolExecutor, 8
  workers; merge stays single-threaded on one connection) and returns the
  docs it read.
  (c) sync_all_cloud pushes only titles whose data ts is strictly newer
  than the remote's, or whose remote doc is missing/unreadable (self-
  heal), in parallel. Data ts = max of the title row's + every watch row's
  updated_at (NOT the doc's top-level stamp, which build_doc sets to build
  time). push_title unchanged for ProgressPusher; build_local_doc
  extracted.
  Commits: 7e9a3b9 (storage), c0ae6a2 (sync). 212 tests pass (7 new).
  Live result: unchanged sync 2.0s / 0 pushes (was ~70s / 30); one changed
  title -> 3.5s / 1 push; first post-rebuild sync 4.35s / 5 self-heal
  pushes (titles whose remote doc was missing/stale from manual testing).
- (2026-11-14) P-M4k (concurrent-replace race, direct patch): live 404 on
  push of movie:687163 ("File not found: 1vHLR..."). Root cause: a
  debounced progress push and a manual sync each run on their OWN
  DriveBackend instance (the factory builds a fresh one for token
  freshness), so their listing caches can't serialize them. Interleaved
  replaces of the same title resolved an id a concurrent writer had
  already deleted (404 on the delete) and could leave two same-name
  files. Fix: a process-wide per-key writer lock (_writer_lock)
  serializes the whole find+delete+create; a 404 on the delete is
  tolerated (old version already gone = the state we wanted), any other
  error still raises. InMemoryDrive made thread-safe (handler under one
  lock) for the race test.
  Commits: 32c5cac. 214 tests pass (2 new: stale-404 tolerance, concurrent
  two-instance write leaves exactly one file — stable over 20 runs).
  Live verification: two real DriveBackend instances raced on
  movie:687163 (the bug's title) — both succeeded, exactly one file,
  doc content unchanged. App sync after: 2.1s / 0 pushes / no error.

- (2026-11-14) v0.2.0 released (commit 6fd6c48): cloud-storage sync
  migration shipped. Tag push -> release.yml built, signed and published the
  NSIS installer, .sig files, updater zip and latest.json; manifest checked
  (version 0.2.0, signed). Pre-push secrets scan of all pushed commits and
  the full tree was clean. 214 tests pass.
- (2026-11-15) v0.2.1 released (commit 3ea42bf). Torbox resolve now adds
  cached-but-not-yet-added torrents via magnet and retries 3x2s (4e084d2);
  frontend guards a missing download_url. downloads.py `_safe_name` strips
  torrent directory components (paths like Show.S01/Show.S01E01.mkv made
  every download fail at 0%); Downloads screen gained a Failed section with
  Remove + Clear all (abd0015). Player reduced to Stop-only (mpv's own keys
  handle pause/seek), time separator fixed, download speed shown (8c843d5).
  build-tauri.bat is now committed (8c843d5). Details: HANDOFF.md.
- (2026-11-27) Security: CORS no longer a wildcard. The API is loopback-
  only, but any page in a local browser could still call 127.0.0.1:8790
  (change settings, start playback, trigger a sync). main.py now allows only
  the Tauri webview (tauri://localhost, http(s)://tauri.localhost) and
  localhost/127.0.0.1 dev origins, and a middleware returns 403 for any
  request with a foreign Origin header (CORS alone still lets "simple"
  body-less POSTs execute). Requests without an Origin (CLI, tests, the Drive
  OAuth callback navigation, poster <img> loads) are unaffected. New
  tests/test_cors.py. Not yet run on the dev box. Also refreshed stale docs
  (README, AGENTS, PLAN as-built notes, PROGRESS, this file).

- (2026-12-01) PR #1 (CORS) merged into main and verified on the dev PC:
  228 tests passed, and the app made only 200 OK requests against the
  CORS-locked dev backend.
- (2026-12-01) Branch feat/logging-bundle-mpv (PR #2), verified on the dev PC
  (240 tests passed, local PyInstaller + Tauri build, launched with port 8790
  free so the bundled backend actually ran):
  - Packaged backend logs to %LOCALAPPDATA%\HomeMedia\logs\backend.log
    (app/logsetup.py: rotating, stdout/stderr, uncaught exceptions, bind
    errors, refused origins; access log off). Shell logs to shell.log (reuse vs
    spawn, missing exe, spawn errors, early exit in the first 30 s).
  - mpv was never bundled. The packaged backend looked for mpv.exe next to
    itself, and only the dev PC worked (C:/ai/mpv fallback). release.yml now
    bundles a pinned, sha256-checked shinchiro build. build-tauri.bat copies
    the local mpv.
  - ROOT CAUSE of "frontend opens, backend doesn't start" (very likely the
    second PC): the logs showed the bundled backend exiting at startup (code 3)
    because Google refused the stored Drive refresh token
    (`token endpoint 400`), which raised out of the lifespan. Offline +
    expired access token did the same, and both killed the 5-min sync loop.
    Fixed: refused refresh -> sync paused + `drive_auth_error`; network errors
    are logged only; startup and loop guard all cloud errors.
  - Signing back in didn't work. /drive/status said "connected" for dead
    tokens, there was no reconnect or disconnect, and the first Reconnect
    button stopped polling immediately. Now: /drive/status has
    needs_reconnect, pending and connect_error; the callback ends the attempt
    on success, cancel or error; POST /drive/disconnect added; Sync panel has
    Reconnect/Disconnect; a top-bar Google Drive dot appears when the sign-in
    dies. The user reconnected on the dev PC: synced, nothing pending, no error.
  - Local builds were running a stale frontend. build-tauri.bat never refreshed
    desktop/dist (beforeBuildCommand is empty), and WebView2 cached main.js?v=2.
    build-tauri.bat now runs `npm run build`, and desktop/scripts/build.cjs
    stamps content hashes onto main.js/styles.css.
  - Found along the way: v0.2.1's release setup.exe was a local Python 3.14
    build, not the CI build its .sig/latest.json describe. Releases come from
    CI only from now on.

- (2026-12-01) PR #2 merged (rebase, 6 commits under Marc's name). Released
  v0.2.2: versions bumped (tauri.conf, package.json/lock, Cargo.toml/lock;
  Cargo had drifted at 0.1.7). The updater endpoint was
  `.../latest/download/{filename}`; Tauri v2 only substitutes
  {{current_version}}/{{target}}/{{arch}}, so the app requested a literal
  `{filename}` and never saw any release. It now points at
  `.../latest/download/latest.json`. latest.json now uses the documented
  static `platforms.windows-x86_64` format and points at the signed setup
  .exe; the step fails if the manifest is malformed. Consequence: installed
  v0.2.1 can't auto-update; install v0.2.2 by hand once per PC.
- (2026-12-01) The v0.2.2 tag was pushed from the dev PC (Marc as tagger). The
  release run passed every step, including Bundle mpv. Verified afterwards:
  - the updater URL serves the new latest.json, whose signature equals the
    `.exe.sig`;
  - the installer has python312.dll, mpv.exe, d3dcompiler_43.dll and the
    new backend modules.

  The installer grew from ~18 MB to ~54 MB, mostly mpv (static FFmpeg build).
- (2026-12-02) Copied the full repo review into docs/review-2026-11-28.md so
  local agents can read it. Before this it lived only in a claude.ai project.
- (2026-12-05) Playback investigation: mpv judder vs Kodi on the dev PC
  (main monitor ~160 Hz, second monitor 60 Hz; test file The Rookie S08E09,
  4K HEVC SDR, 25 fps). Full write-up: docs/playback-smoothness.md.
  - mpv had been launched with no options: no hwdec, video-sync=audio,
    windowed, on the primary monitor.
  - mpv's stats: "60 Hz (specified)" but "~160 Hz (estimated)" on either
    monitor, VSync ratio 6.4, hundreds of Mistimed/Delayed frames.
  - Read Kodi's source: with sync-to-display off it uses a fullscreen window,
    QPC as master clock and per-pass frame selection, and never reads
    presentation feedback.
  - PresentMon 2.6.1 (30 s per capture, 60 Hz monitor):
    - Kodi and mpv's window both Composed: Flip, 160 presents/s, ~45% shown;
    - mpv exclusive: Hardware: Independent Flip, 60/s.
  - Root cause: mpv's flip-model "displayed at" feedback is wrong through a
    compositor running at the highest refresh rate.
- (2026-12-05) PR #3 (fix/mpv-playback-screen), merged:
  - hwdec=auto-safe and fs on every launch;
  - mpv opens on the app's monitor (backend/app/display.py, EnumDisplayMonitors
    index = mpv --screen on Windows);
  - playback_mode setting + Settings -> Playback panel, exclusive fullscreen
    as default (commits e6ff0ed, 73d9d91, 559f38d).
- (2026-12-05) PR #4 (fix/tmdb-id-collision), merged (f7ebd2b stopgap, then
  c610579 full fix): titles, watch_progress and downloads keyed by
  (tmdb_id, type).
  - Startup migration db._migrate_type_identity: type columns + backfill,
    unique index titles(tmdb_id, type), a one-time repair of flipped rows,
    and a DB backup <db>.pre-type-identity.bak.
  - Continue Watching now uses the typed TMDB lookup; its untyped,
    movie-first lookup was what turned The Rookie (tv 79744) into Susanna
    tutta panna (movie 79744).
  - Sync docs build and merge by type; episode rows in movie docs are dropped.
  - Every API takes an optional type (inferred by
    title_identity.resolve_type when missing).
  - Verified on the dev PC: the DB migrated, the backup was written, The
    Rookie was restored. 267 tests at the time.
- (2026-12-05) PR #5 (fix/stop-saves-position), merged (65d6bad, d71c504,
  9f0a4a6, 1f6d44b):
  - progress never saved after #4: the nowplaying route read detail:<id>
    while the cache key had become detail:<id>:<type>, so saves had no
    title_id (422, swallowed). Fixed with detailKey() plus a fallback.
    Found by reading the user's DB (the last updated_at was hours old).
    Confirmed with a headless-browser harness (real backend, fake mpv):
    before, 0 rows written; after, autosave and Stop both write;
  - Stop after mpv was closed stored 0: added MpvClient.last_position;
    /play/progress never stores a missing position;
  - fullscreen pinned to the app's monitor: dropped --fs-screen;
  - Kodi-style window mode removed;
  - window mode uses --d3d11-flip=no.

  All tested on the dev PC before the PR was opened.
- (2026-12-05) Built main @ 51da84d into the main checkout on the dev PC:
  local main = origin/main, 272 tests passed, exe and installer built.
- (2026-12-05) PR #6 (release/v0.2.3) merged; tag v0.2.3 on 0979810 pushed
  from the dev PC. Release run 47576611419 passed every step. The release is
  published and latest; latest.json is 0.2.3, signed, and points at
  Home.Media_0.2.3_x64-setup.exe.
- (2026-12-05) Cleanup on the dev PC (scripted, plan shown and confirmed):
  - removed worktrees home-media-mpv, -p0a, -p0b, -p1, -p2 (all clean,
    nothing unpushed) and the test worktree home-media-pr4 (content identical
    to 1f6d44b);
  - removed the empty home-media-torbox folder;
  - deleted merged local branches (mpv, p0a/backend-scaffold, p0b/tauri-shell,
    p1/tmdb, p2/cocoscrapers, pm1/device-column, pm2/storage-adapter,
    pm3/sync-engine, torbox) and merged GitHub branches. GitHub now has only
    main.
- (2026-12-05) Docs: HANDOFF, STATE, PLAN, PROGRESS, README and AGENTS
  updated. New docs/playback-smoothness.md (the investigation) and
  docs/review-2026-12-05.md (review of the v0.2.3 work + open backlog).
- (2026-12-05) Fresh install (second PC, v0.2.3): synced progress never
  reached Continue Watching. _merge_doc skipped every doc whose title wasn't
  already in the local DB, so a new machine only got progress for titles it
  had opened. Now a doc with watch progress valid for its type creates its
  title (copied with the doc's timestamps, so nothing is re-pushed);
  browse-only docs are still skipped (branch fix/sync-creates-watched-titles).
- (2026-12-05) Continue Watching keeps a show until you're caught up. The
  old rule dropped a show once every *started* episode was complete, so
  finishing The Rookie S8E9 removed it with E10-18 still to watch. Now
  `watch_list` takes the furthest completed episode (specials ignored) as
  where you're up to: an unfinished started episode after it is the resume
  target; otherwise `next_aired_episode()` picks the next episode from the
  show's TMDB `seasons` and `last_episode_to_air` (episode_count includes
  announced episodes, so the aired check matters) and the card opens there
  with no progress. Shows drop out when caught up on aired episodes; partly
  watched episodes before the furthest completed one no longer hold a show in
  the row. TMDB details are cached 7 days, so a newly aired episode of a
  caught-up show can take up to a week to bring it back.
- (2026-12-05) Trakt import fixed: it imported almost nothing. Trakt's
  /users/{u}/history items carry `show` next to `episode` (not inside it) and
  date the play in `watched_at`; `_parse_history_item` read
  `episode.show.ids.tmdb` and `played_at`, so every episode was skipped as
  "no TMDB id" and movies were imported with completed_at "". The tests used
  the same wrong shape, so they passed. Fixtures now use the real shape
  (REAL_HISTORY in test_trakt.py). Episodes without season/number are
  skipped. A re-import fills a missing completed_at without bumping
  updated_at. Imported rows keep updated_at = import time on purpose: cloud
  sync pushes a title only when its data timestamp is newer than the remote
  doc's.
- (2026-12-05) v0.2.4. Fixes from testing v0.2.3 on a fresh HTPC install:
  Trakt reminder can be dismissed; Drive sync creates titles that have watch
  progress (fresh-install Continue Watching); Torbox sources not yet in the
  account resolve (bypass_cache polling by torrent id, readable reasons,
  episode picked from season packs, network errors no longer a bare 500);
  Continue Watching keeps a show until you're caught up and is ordered by
  when you watched; the Trakt import reads Trakt's real history shape.
  Updater: install_update now downloads, stops the backend, then installs.
  On Windows the plugin calls std::process::exit(0) right after starting
  the installer, so the window-close handler that kills the backend never
  ran; the backend kept resources\home-media locked and stayed on :8790,
  where the next launch reused it. The fix is in the *updating* app, so it
  first applies to updates made from v0.2.4: a v0.2.3 -> v0.2.4 update can
  still hit the locked backend (end home-media.exe in Task Manager and
  retry the installer if it reports a file it can't write).
- (2026-12-05) v0.2.4 released: PR #8 (release/v0.2.4, all the fixes above
  plus the updater fix), tag v0.2.4 pushed by the user (this session's
  GitHub access can't push tags: 403). CI green; latest.json -> 0.2.4.
- (2026-12-05) Context menu + unmark watched. A reusable menu (main.js
  `openContextMenu`, styles `.ctx-menu`) opens on right-click, the Menu key /
  Shift+F10, or holding Enter for 1.4 s on a card (Kodi-style; HOLD_MS; 2 s
  felt too long). A short Enter press now activates on *release*, since a tap
  can't be told from the start of a hold until the key comes up; a bar fills
  across the card while held. Keys are taken in a document capture listener so
  a card's Enter never reaches the older handlers. Target: a focused episode
  card, else the focus-map card (Home's keyboard highlight), never a card that
  merely kept DOM focus from a click. Menus: poster cards act on the whole
  title (movie: Play, Open details, Mark/Unmark watched; show: Open details,
  Mark/Unmark show watched; Continue Watching adds Play S/E for shows and
  Remove from Continue Watching); episode cards: Play, Mark/Unmark episode,
  Mark watched up to here, Mark/Unmark season. Labels everywhere say what a
  click does for the current selection (hovering a watched episode shows
  "Unmark episode watched"). Season/show marking only marks aired episodes
  (TMDB last_episode_to_air) not already marked, and re-marking keeps the
  original completed_at. Backend: POST /watch/uncomplete (row kept with
  completed=0, position 0, fresh updated_at, so sync carries it; deleting
  would be undone by another device's doc), /watch/complete takes an
  `episodes` list, GET /watch/progress/{id}/watched, POST /watch/hide (table
  continue_hidden, local to the device; a title returns once watched again).
  Continue Watching ignores rows that are neither watched nor started. Fixed:
  "Mark season watched" used the first-shown season's episode count; marking
  didn't update the cards until reload.
- (2026-12-05) v0.2.5 released: the context menu + unmark watched (above).
  PR #9 (feat/episode-context-menu) and PR #10 (release/v0.2.5); tag v0.2.5
  on 5ce0867 pushed by the user. CI green; latest.json -> 0.2.5, installer
  and .sig present. Updates made from v0.2.4 or later install with the
  backend stopped first (the updater fix).
- (2026-12-05) Wrap-up: GitHub has only main again (fix/*, test/2026-12-06,
  release/*, feat/* deleted after merging). The dev-PC scripts moved into
  the repo: scripts/build-test.bat (build any pushed branch in the reusable
  C:\ai\repos\home-media-test worktree) and scripts/sync-main.bat (main
  checkout = origin/main, prune gone branches + worktrees, clear the build
  log, rebuild main). The context-menu browser test is
  desktop/tests/smoke_context_menu.py. Docs updated (PR #11); new
  docs/review-2026-12-05-v0.2.5.md. The user ran scripts\sync-main.bat on
  the dev PC: SYNC OK, main checkout = origin/main (42eb903) and rebuilt.
- (2026-12-07) Power button (Sync and quit) fixed, PR #13. It never quit:
  `exitAndSync` closed the window through `window.__TAURI__`, which is
  undefined (withGlobalTauri is off), so it fell back to `window.close()`,
  which WebView2 ignores on the main window. The pulse started before the
  confirm and never stopped, even after Cancel, so the button looked hung.
  It never synced either: the shell hard-kills the backend on close, so
  progress still in the 30 s push queue was lost. Now: confirm first; save
  progress, stop mpv, `POST /sync?reason=quit` (15 s cap, so an offline PC
  still quits), then the new shell command `quit_app` (lib.rs) stops the
  backend and calls app.exit(0). `/sync` logs `sync (quit|manual):
  pushed=N pulled=N error=...` to backend.log (warning on error, "skipped"
  when Drive isn't connected). New tests: desktop/tests/smoke_quit.py (10
  checks, fully faked, no backend) and backend/tests/test_sync_route.py.
  Verified on the dev PC on the main build: shell.log "quit requested" then
  "stopped backend" in the same second; backend.log "sync (quit):
  pushed=1 pulled=0 error=None" after a short episode.
- (2026-12-07) v0.2.6 released: PR #14 (release/v0.2.6, the five version
  files), tag v0.2.6 on 816557a pushed by the user. CI green; latest.json ->
  0.2.6, installer, .nsis.zip and both .sig present. The only code change
  since v0.2.5 is PR #13 (power button).
- (2026-12-07) Wrap-up: docs updated (this PR), new
  docs/review-2026-12-07-v0.2.6.md (the X button still hard-kills, stuck
  downloads after a quit, the backend's graceful shutdown never runs,
  silent background sync errors). fix/quit-button and release/v0.2.6
  deleted after merging; GitHub has only main. The dev PC's main checkout
  was brought to origin/main by scripts\sync-main.bat after PR #13 and
  rebuilt.
- (2026-12-07) v0.3.0 planned with the user ("press Play and it just
  works"): 23 items in three test rounds plus a release gate. Summary and
  decisions: PLAN.md S17; per-item design: docs/plan-v0.3.0.md. After the
  v0.2.6 wrap-up the user confirmed on the HTPC that dismissing the Trakt dot
  sticks and the first Drive sync fills Continue Watching (both checks
  deferred since v0.2.4 are closed). Found while planning: when an episode
  ends by itself, mpv's window closes but the process stays alive (--idle),
  so Now Playing never leaves; the source list doesn't take keyboard focus
  (the detail page's handlers keep it and swallow arrows/Enter); downloads
  with the same torrent file name append into one file.
- (2026-12-07) v0.3.0 baseline: scripts/measure.ps1 (PR #17) run on the
  HTPC on v0.2.6, results in docs/perf-baseline.md (idle ~590 MB total,
  WebView2 ~480 MB; the backend uses ~5% CPU while downloading). The user
  updated the HTPC 0.2.5 -> 0.2.6 with the in-app updater without problems,
  and noticed the startup update bubble never appears: checkForUpdateOnStartup
  compares the result to `true`, but check_for_update returns the update's
  details or null. Added as item 24 (fix, amber, version, 12 h re-check).
- (2026-12-08) v0.3.0 round 1 (branch v0.3.0/round-1, three tracks
  merged: playback, downloads, shutdown). Playback: the backend watches mpv
  (app/playback.py) and saves progress every 10 s and on pause, watched at
  90%; mpv commands share one lock; Now Playing leaves when the episode ends
  or mpv closes, and shows "Couldn't play this file" when a source never
  starts (45 s). Drive pushes run in a worker thread. Downloads: a season
  column (migration with a backup to home_media.db.pre-download-season.bak),
  season folders (`Show/Season 01/Show S01E02.ext`), one file per title,
  progress written at most once a second, a reason on each failure, and a
  download cut off by quitting is marked "Stopped when the app closed" on
  the next launch. Shutdown: the window's X goes through the same quit flow
  as the power button (it asks only when a download is running); the shell
  asks the backend to stop (POST /shutdown) and kills it only after 5 s;
  one full sync at a time ("already syncing" for Sync now). The user tested
  the build on the dev PC: X while playing, quit during a download, season
  folders, an episode ending, progress while browsing. They found closing
  slow (7-10 s): the close sync was a full sync that read every title from
  Drive. Leaving the app now pushes only the titles changed on this PC
  (pusher flush, failed pushes retried, no pull); closing takes about 3 s,
  most of it the one Drive write. 391 backend tests; browser tests
  smoke_quit 17/17, smoke_nowplaying 11/11, smoke_downloads 7/7.
- (2026-12-08) v0.3.0 round 2 (branch v0.3.0/round-2; three parallel
  tracks merged: settings, sources, air dates). Settings is a rail of five
  categories (Playback, Language, Accounts, Storage, About) from a SETTINGS
  registry; only the open category loads; new Downloads and Logs panels;
  it moves real focus itself (Up/Down within a card, Left/Right between
  cards). The update bubble works (it compared the shell's result with
  true), is amber, names the version and re-checks every 12 h. One-click
  Play plays the top source with a status box (Settings: "Always show the
  source list", and "If it fails": open the list or try the next 3); a
  Sources button and "Choose source…"/"Download" in the card menus. The
  source list takes keyboard focus; rows show each step and errors inline.
  Sources are cached 30 min keyed by (tmdb_id, type, season, episode), the
  answer echoes its key and the picker checks it. Torbox "not cached" is
  re-checked after 6 h. Languages: every /play sets alang/slang (original
  language first for non-English titles, setting on by default) and
  subs-with-matching-audio=forced, subs-fallback=no over IPC. Episode cards
  show air dates ("Airs …" when unaired); airing shows' TMDB details
  refresh every 12 h. build-test.bat runs the browser tests
  (desktop/tests/run_all.py, all faked; smoke_context_menu no longer needs
  a dev backend). The user tested the build on the dev PC; fixes from that
  test are in the branch (Download in menus, Cancel/Refresh keys, card
  navigation in Settings, language dropdowns like the season selector,
  wrapping paths). 446 backend tests, 10 browser tests.
- (2026-12-08) v0.3.0 round 3 (branch v0.3.0/round-3). Continue Watching
  looks titles up 4 at a time without the IMDb request; measured on a copy
  of the user's DB (scripts/measure_home.py, 49 titles, 9 cards): cold
  2,403 ms -> 1,016 ms, warm 111 -> 59 ms, half the requests (results in
  docs/perf-baseline.md). "Remove from Continue Watching" syncs: the
  title doc carries hidden_at (DOC_VERSION stays 1), /watch/hide schedules
  a push; tested between the PCs. HDR: with Windows HDR on, mpv's HDR is
  right (PQ/BT.2020, HDR10+ and Dolby Vision fine); with it off mpv
  tone-maps to SDR, and mpv can't switch Windows HDR. Switching HDR while
  a file played made mpv follow by itself, so the app now does it like
  Kodi (app/hdr.py): for a pq/hlg video it turns Windows HDR on for mpv's
  display (Win11 24H2 SET_HDR_STATE, else SET_ADVANCED_COLOR_STATE) and
  off when playback ends, only if it turned it on, and undoes a crash's
  switch at launch. Tested on the dev PC: on for the HDR10+/DV file, back
  to SDR on close, nothing for an SDR file. scripts/hdr_check.py reads
  and toggles a display. The first build to run the browser tests on
  Windows found two Linux-only tests (zoneinfo without tzdata; a check
  racing the status box -> source list handover); both fixed. 501 backend
  tests, 10 browser tests.
- (2026-12-08) Release candidate v0.3.0 (branch release/v0.3.0): version
  bumped in the five files. Built on the dev PC with the installed 0.2.6's
  pinned mpv (MPV_SOURCE) so the HTPC resource check against the 0.2.6
  baseline compares like with like; the local installer goes on the HTPC
  for measure.ps1 (item 23). The tag waits for that check.
- (2026-12-08) 0.3.0 resource check on the HTPC passed (item 23): total
  memory idle -3.5%, browsing +0.6%, playing -5.0%, downloading +6.7%;
  CPU +0.03, +0.2, -0.9, +1.6 points. Playing is lighter (backend 0.45 ->
  0.13% CPU). Downloading CPU rose rather than fell (speed not recorded);
  the backend is 15-23 MB larger. Details in docs/perf-baseline.md.
- (2026-12-08) v0.3.0 released by CI (tag on 5df366e): published, workflow
  green, setup .exe + .sig, .nsis.zip + .sig, latest.json (0.3.0, signed,
  url downloads). Wrap-up: GitHub has only main; sandbox worktrees and
  branches removed; the pinned-mpv download removed from the dev PC's
  scratch folder. Docs: HANDOFF rewritten, PLAN S17.9 as built, README
  (Play, languages, HDR, downloads, quitting), AGENTS (scripts, RC builds),
  docs/review-2026-12-08-v0.3.0.md (new backlog; top: tests in CI, HDR
  between back-to-back episodes, a listener leak in Settings > Language).
  The HTPC still runs the local RC build: install the official setup once.
- (2026-12-08) After the 0.3.0 wrap-up: docs PR #23 merged, sync-main run
  on the dev PC (main = origin/main f592884, only main left, rebuilt as
  0.3.0). The HTPC runs the official 0.3.0 setup, and HDR switching works
  on its TV as well as on the dev monitor.
- (2026-12-08) HDR switches before the film starts (review §8, branch
  hdr/switch-before-play): when the switcher could act, /play loads the
  file paused, waits for the first frame's video params (up to 3 s), lets
  HdrSwitcher decide, waits 1.75 s after a switch and unpauses; it always
  unpauses and switches back if loading fails. The user's test on the dev
  PC: 1.5 s still cut off the start, 1.75 s is right; SDR files start as
  before. 512 backend tests.
- (2026-12-08) v0.3.1 round 1 (PR #25): faster launch. The Drive sign-in
  and startup pull run in the background (GET /sync/startup; Continue
  Watching refreshes once if the pull changed rows), the frontend checks
  /health every 150 ms, Home doesn't wait for the service checks, and
  backend.log gets a "startup:" timing line. Dev PC: startup 4.4 s ->
  0.04 s, Home drawn 1.5 s after the window starts loading, pull 4.7-5 s
  in the background. Also: download cancel no longer fails the first
  time (WinError 32: the file is deleted after the task closes it),
  review §3 (one outside-click handler for settings dropdowns), §5
  (measure.ps1 dl_mb_s; dev PC 36.94 MB/s), §4 (providers load once;
  opt-in HM_TRACEMALLOC=1; startup memory unchanged since 0.2.6, the first
  scrape is the extra).
- (2026-12-08) v0.3.1 round 2 (PR #26): a progress bar and checkmark on
  every poster card from POST /watch/status (movie position; show watched
  / aired regular episodes, done when caught up). 530 backend tests, 12
  browser tests.
- (2026-12-08) Release prep v0.3.1 (branch release/v0.3.1): version
  bumped in the five files.
- (2026-12-08) v0.3.1 released by CI (tag on 0e39237): published, workflow
  green, setup .exe + .sig, .nsis.zip + .sig, latest.json (0.3.1, signed,
  url downloads). GitHub has only main.
- (2026-12-08) v0.4.0 scoped: anime seasons and sources
  (docs/plan-v0.4.0.md). scripts/anime_survey.py surveyed 330 anime on
  TMDB: TMDB's seasons are right for most; 29 shows are lumped into fewer
  seasons, and 22 of those (all the modern ones, including the user's
  Jujutsu Kaisen, Solo Leveling, Blue Box and Apothecary Diaries) have a
  "Seasons" episode group that gives the real seasons. Air-date gaps are
  not a safe rule; Anime-Lists' TMDB seasons are out of date.
- (2026-12-09) v0.4.0 round 1 (PR #29): anime seasons. A show TMDB lumps
  into fewer seasons gets a layout from its "Seasons" episode group
  (app/seasons.py); storage stays in TMDB numbering, the page and every
  label show the real numbers, the layout choice syncs (season_layout in
  the title doc). The detail page moved into desktop/src/detail.js.
  Downloads of anime are named by the real numbers (display_season /
  display_episode columns). Also review 2026-12-08 §6 (quit waits less
  than the frontend) and §9 (the sync loop logs failed titles).
- (2026-12-09) v0.4.0 round 2 (PR #30): anime sources from nyaa
  (app/anime_sources.py) next to Cocoscrapers, searched by the real season
  and absolute number; pack file picking by every numbering, and an anime
  pack without the episode plays nothing; Dual Audio / Dub / Season Pack /
  EN Subs tags and ranking by the Language settings. Faster lists for every
  title: bitcq, mediafusion and Cocoscrapers' nyaa off, a 5 s scrape
  limit, one batched TorBox cached check. HDR switches the monitor the app
  is on; full subtitles over "Signs & Songs".
- (2026-12-09) v0.4.0 round 3 (PR #31): rewatching resets progress after
  2 minutes; Library cards show progress; Download season (a backend job,
  app/season_downloads.py: two at a time, up to 3 sources an episode, one
  more try once its downloads finish); the detail page's Download and
  Watched groups (no Mark episode button; cards are selected after a
  250 ms rest; Play's label follows the selection); a season-name heading
  when the name says more than "Season N". build-test.bat skips unchanged
  parts and run_all.py runs the browser tests 4 at a time, retrying a
  failed one alone. 575 backend tests, 13 browser tests.
- (2026-12-09) Sync fix (PR #32): pull() used pool.map, whose results stop
  at the first read that raises; one Drive ReadTimeout made every later
  title fail with StopIteration and the loop pushed 30 unread titles. Each
  read is now its own future, an unread title isn't pushed that round, and
  nothing is pushed when the listing fails. 579 backend tests. Not yet
  tested on the dev PC.
- (2026-12-09) Release prep v0.4.0 (branch release/v0.4.0, PR #33):
  version bumped in the five files.
- (2026-12-09) v0.4.0 released by CI (tag on 2d66426): published, workflow
  green, setup .exe + .sig, .nsis.zip + .sig, latest.json (0.4.0, signed,
  url downloads, 206). GitHub has only main. Wrap-up: sandbox worktrees and
  branches removed; on the dev PC the two probe scripts staged in
  C:\ai\repos\scratch and an old staged sync-main.bat in %TEMP% were
  deleted. New backlog: docs/review-2026-12-09-v0.4.0.md (top: a download
  cancelled during a season download comes back; lookups fail while
  downloads use the bandwidth; the season heading can repeat the show's
  name).
- (2026-12-09) v0.4.1 fixes (PR #35, tested on the dev PC): review
  2026-12-09 §1 (a download you cancel or remove during a season download
  isn't started again), §2 (downloads pause while a source lookup runs, at
  most 15 s), §3 (no season name that repeats the show's name), §5
  (Cocoscrapers' SyntaxWarnings ignored). Browser tests wait for main.js,
  not just #power; display.py's docstring escape. §4 (HTTP 400) waits for
  its log line. 585 backend tests, 13 browser tests.
- (2026-12-09) Release prep v0.4.1 (branch release/v0.4.1): version bumped
  in the five files. Next: an Anime tab (0.4.2).
- (2026-12-09) v0.4.1 released by CI (tag on e8728c7): published, workflow
  green, 5 assets, latest.json 0.4.1 (signed, url downloads, 206).
- (2026-12-10) Anime tab (PR #37, tested on the dev PC): All / Movies /
  TV / Anime tabs on Home, Search and Library, with All / Shows / Movies
  under Anime; each screen remembers its tab (localStorage hm.tabs.*).
  Anime = Animation (genre 16) and Japanese (original language ja or
  origin country JP). GET /tmdb/anime gives the Anime home rows (airing,
  popular, new, top rated); library and Continue Watching items carry
  "anime". 587 backend tests, 14 browser tests.
- (2026-12-10) Google sign-in published ("In production") with a home
  page, privacy policy and terms on GitHub Pages (gh-pages branch,
  marcpelve.github.io/home-media/). Full Drive access needed Google's
  verification, so Drive now asks for drive.file only (PR #38): the app
  sees only the files it created, which is all it uses. Reconnecting
  reuses the saved HomeMedia folder when it can see it. Drive reads get
  15 s and one retry on a timeout (a sync lost 4 titles to the 5 s
  default). Tested on the dev PC. 592 backend tests.
- (2026-12-10) Release prep v0.4.2 (branch release/v0.4.2, PR #39):
  version bumped in the five files.
- (2026-12-10) v0.4.2 released by CI (tag on 31295fb): published, workflow
  green, setup .exe + .sig, .nsis.zip + .sig, latest.json (0.4.2, signed,
  url downloads, 206). GitHub has main and gh-pages. privacy.html now says
  the app can see only the files it created. Wrap-up: sandbox branches
  removed. New backlog: docs/review-2026-12-10-v0.4.2.md.
- (2026-12-10) HTPC updated to 0.4.2 and Drive reconnected; the dev PC's
  next launch pulled 121 rows from it (backend.log 22:37), so progress
  syncs both ways again.
- (2026-12-10) v0.4.3 round 1 (branch v0.4.3/round-1, docs/plan-v0.4.3.md,
  PLAN.md S20): recommendations from TMDB (Recommended for You and Because
  You Watched X, the last two rows on Home), Trakt import-only (no dot),
  review 2026-12-10 §1 (quit budget), §2 (Anime tab survives one failed
  call), §5 (Library offline lookup), the sync reads only changed Drive docs,
  and a Host check. 617 backend tests, 15 browser tests. Not yet tested on
  the dev PC.
- (2026-12-19) Sync panel (PR #41, merged to main, then merged into
  v0.4.3/round-1): "pending" counts titles with changes on this PC that
  Drive doesn't have (the pusher's queue and failures, plus this device's
  rows newer than the last full sync that the pusher hasn't pushed), not
  every row newer than the last sync; Sync now re-renders the panel; sync
  times in local time. Tested on the dev PC.
- (2026-12-19) Round 1 tested on the dev PC: logs clean, changed-only sync
  ("0 read, 156 unchanged"), quitting mid-play reaches the HTPC. Fixes from
  testing on the branch: Because You Watched is one row per tab (an anime
  watched last left Movies and TV with none), and Low spec HDR
  (app/hdr_lowspec.py, Settings > Playback > HDR > "On an SDR screen"):
  vo=gpu + the fast profile for an HDR video on a screen that stays SDR,
  found with the user's tests in mpv's console on the HTPC (gpu-next took
  39 ms per frame on its 4K30 TV; docs/playback-smoothness.md). Falls back
  to video-sync=audio only when frames keep coming late. 666 backend tests,
  16 browser tests. PR #42.
- (2026-12-19) Release prep v0.4.3 (branch release/v0.4.3): version bumped
  in the five files. The user tests Low spec with the release itself.
- (2026-12-19) v0.4.3 released by CI (tag on 9c3e8f2, PRs #42 and #43):
  published, workflow green, setup .exe + .sig, .nsis.zip + .sig,
  latest.json (0.4.3, signed, url downloads, 206). GitHub has main and
  gh-pages. Wrap-up: sandbox branches removed; nothing created on the PCs.
  New backlog: docs/review-2026-12-19-v0.4.3.md (For You per tab; our own
  pushes re-read once; Low spec's first real run on the HTPC).
- (2026-12-23) HTPC testing moved to `ssh htpc` (PR #45). Low spec works on
  the HTPC: Dexter: Original Sin S1E3 and The Odyssey, both Dolby Vision
  profile 8, no fallback; the SDR Odyssey after the HDR one played with the
  normal settings (mpv had been closed in between).
- (2026-12-23) 0.4.4 round 1 (PR #46), tested on the dev PC: Recommended for
  You per tab; Dolby Vision-only releases last with Low spec on an SDR
  screen (Severance S1E1 was the test); our own pushes aren't read again (27
  uploads, none re-read); two docs for one title on Drive are merged (the
  user's Drive had two 1368337.json, and the dev PC read the older one); a
  push merges the other PC's newer doc first. 713 backend tests, 16 browser
  tests.
- (2026-12-23) Release prep v0.4.4 (branch release/v0.4.4): version bumped
  in the five files.
- (2026-12-23) v0.4.4 released by CI (tag on c4f6b31, PRs #46 and #47):
  published, workflow green, assets and latest.json checked (0.4.4, signed,
  url downloads, 206).
- (2026-12-23) 0.4.5, the refactor planned for 0.6.0: tests on GitHub for
  every push (PR #48), build version in About and backend.log (PR #49), and
  main.js split into 16 files by area, cut in place (branch
  v0.4.5/split-main). Tested on the dev PC: every screen, menus, playback,
  quitting. 721 backend tests, 17 browser tests.
- (2026-12-23) Code review before 0.5.0 (branch v0.4.5/fixes; details in
  PLAN.md). Fixed: a season pack without the episode played its largest file;
  browsing uploaded titles to Drive (124 of 186 docs were browse-only);
  Torbox down = one request per source; "cached" answers never expired and
  Play ignored them; saved TMDB details unused when offline, old answers
  never removed; slow answers drew over the screen you'd moved on to or under
  the wrong season; playing from the Library broke the show's page; resuming
  a complete download always failed. Tests: test_review_fixes.py,
  smoke_leaving_pages.py.
- (2026-12-23) Drive sign-in without typing the client ID and secret: releases
  carry the Google client from the DRIVE_CLIENT_ID / DRIVE_CLIENT_SECRET
  repository secrets (app/drive_client.py), and the sign-in uses PKCE. A client
  already saved on a PC is still the one used.
- (2026-12-23) 0.4.5 fixes and Drive sign-in merged (PR #51), tested on the
  dev PC: Play, browsing then Sync now (0 pushed), seasons, Library, and a
  fresh install (own LOCALAPPDATA) that connected with the built-in client,
  found the existing folder and pulled all 186 titles. 771 backend tests, 18
  browser test files. Later: a new install without a TMDB key logs one
  "LocalProtocolError" warning per title; harmless.
- (2026-12-23) Release prep v0.4.5 (branch release/v0.4.5): version bumped
  in the five files. Needs the DRIVE_CLIENT_ID and DRIVE_CLIENT_SECRET
  repository secrets before the tag.
- (2026-12-23) v0.4.5 released by CI (tag on e94e02c, PRs #48-#52):
  published, workflow green, latest.json 0.4.5, signature valid, url
  downloads (206). The installer was unpacked: it has the same Google client
  the dev PC's test build had, and build.json says 0.4.5 release e94e02c.
- (2026-12-23) Docs after the release: docs/review-2026-12-23-v0.4.5.md,
  HANDOFF, PROGRESS, AGENTS, PLAN S21.
- (2026-12-23) sync-main.bat's build stopped on a test (test_library's hide
  test found the user's real show 247718). TestClient(app) runs the real
  startup, which used the checkout's data/ and backend/.env; its background
  pull read November's leftovers in backend/data/storage and, when slow,
  wrote them into the test's DB. Every test now gets an empty folder and no
  keys (conftest._own_data, test_own_data.py). No app code changed.
- (2026-12-23) HTPC on 0.4.5: HDR (Low spec) then SDR without closing mpv
  works (backend.log: `restarting mpv: ... (hdr low spec was on)`; the user:
  smooth, the switch quick and seamless). The button test passed there too:
  all three rounds, both buttons sharp, no flicker. Review 2026-12-23 §1 done.
- (2026-12-23) 0.5.0 play next built (branch v0.5.0/play-next; PLAN.md S22),
  with review 2026-12-23 §2 and §3 and the tests' own data folder.
- (2026-12-24) Play next tested on the dev PC (Dexter: Resurrection E1-E7).
  Worked: the countdown and a quick start, Cancel, Still watching? after two,
  HDR kept from episode to episode and off afterwards, the setting. Fixed from
  testing: the Play next button showed once for 15 s and never again; now it
  comes up on mouse movement to the end of the episode. It also took every
  left click while it was up, the seek bar's too. Tested again: all fixed.
  The button now starts at 88% (85% was too early).
- (2026-12-24) Decided: files that don't mark their credits keep the mouse
  button and the countdown over the last 12 s. No guessing the credits from
  the show's other episodes; the button is there for exactly this.
- (2026-12-24) One pinned mpv for every build (branch v0.5.0/mpv-pinning;
  AGENTS.md, "mpv"). Local builds had copied C:\ai\mpv\mpv.exe
  (v0.42.0-5-g55d3feb45) while releases shipped bcde6b93cc, 33 commits later,
  and the installed app fell back to any mpv on the PC without a word. Now
  About and backend.log say which mpv it is, a missing one is an error, a
  personal mpv.conf is ignored, and GitHub runs the real mpv.exe on every
  push. Kept apart: a newer mpv, to compare on both PCs. Tested on the dev PC:
  About right, playback as before. PR #55.
- (2026-12-24) mpv 20261210 on the dev PC (branch v0.5.0/mpv-20261210): HDR
  with switching, without (Best quality), and Low spec all look good and
  normal to the user in Exclusive fullscreen, and so does HDR in Fullscreen
  window. HTPC, Exclusive fullscreen: Low spec HDR and an SDR title look good;
  Best quality HDR lags as before (what Low spec is for). Both logs clean.
- (2026-12-24) A close button over the video (X, top right, on mouse
  movement), for people who don't use the keyboard: the same as `q`. Branch
  v0.5.0/close-button. The Back button waits for the mini player.
  After the user's first look: smaller (72 to 60) and a 0.5 s fade. If the
  fade is good, the play next buttons may get it too.
- (2026-12-24) Skip intro (branch v0.5.0/skip-intro), from the file's chapters
  only. The rule was tried on 145 real episodes' chapter lists: 106 of 110
  openings found (the rest are under 10 s), nothing that was story. Many files
  have no named chapters; backend.log lists the first ones for each episode
  ("skip intro: no intro among the chapters"), which shows how often.
- (2026-12-24) AniSkip looked at and left out: its data of 2026-12-21 has two
  submissions for the same length for 4,845 episodes, and they agree within
  3 s for 48%. It also needs a TMDB-to-MyAnimeList table (Fribb/anime-lists,
  by TVDB season). TheIntroDB, IntroDB and SkipDB are free for other shows,
  and contradict each other too.
- (2026-12-24) The X tested on the dev PC: good, and the user wants the fade
  on the other buttons too. Done.
- (2026-12-24) A review of 0.5.0 by an agent that didn't write it, each point
  proven with the real mpv or a test. Fixed (branch v0.5.0/round-2, which has
  everything of 0.5.0 together): a lost connection in the last 20% marked the
  episode watched and started the next one; "Post-Credits Scene" chapters were
  taken for credits; Next episode while paused loaded the next one paused; Low
  spec's fallback was 8 times as sensitive while a button was up; Stop in the
  moment of the hand-over didn't stop it; after loadfile the old file's
  duration and "eof" could still be read (resume point ignored, HDR decided
  from the old file, tracking ended); closing mpv during the hand-over opened
  a new one or waited 15 s; a press lost with auto-play off. Left: the buttons
  are too wide for a window under about 700 px.
- (2026-12-24) Shows TMDB numbers straight through (Naruto S2 = E53-104) use
  their real numbers. The app assumed 1..episode_count for every season, so
  Continue Watching and play next offered episodes that don't exist, marking
  and season downloads missed the real ones, posters never got their
  checkmark, and searches used the wrong absolute number. One rule per side:
  `seasons.season_starts` and `seasonStart` (watched.js); change both. Run over
  the survey's 330 anime: it finds all 8 such shows and no other. Crayon
  Shin-chan is still one off (TMDB's season 1 count). Known limit: a running
  show reads as normal until its last season passes its own count. Old rows
  stay, and are read as a position in the season (S3E1 = S3E105).
- (2026-12-24) Small leftovers from the old reviews (branch
  v0.5.0/small-fixes): TMDB images are fetched without our token, saved whole
  or not at all, only into the poster folder, and a failed refresh keeps the
  old one; a show card's menu works without TMDB (only Mark show watched is
  greyed out); two saves of one title at once can't make two progress rows;
  "pending" counts titles the last full sync couldn't push; the shell's
  open_url opens only web pages and folders; dead code removed.
- (2026-12-24) "Drive's HTTP clients are never closed" (review 2026-11-28
  §3.7): measured, not a leak; Python frees them.
- (2026-12-24) The user's test of v0.5.0/round-2 (3cc4649). HTPC, Exclusive +
  Low spec: buttons and fades good, slightly less smooth than on the dev PC,
  which the user puts down to the TV's 30 Hz; UI size fine (40 inch 4K TV at
  2 m, 350% scaling). Both "Open folder" buttons opened. Skip intro never
  showed, because none of the six files names its intro: Dexter: Resurrection
  S1E9 and S1E10 mark only a recap, Game of Thrones S5E1 has numbered chapters,
  House of the Dragon S3E8 has chapter times an hour off, Blue Box and The
  Apothecary Diaries have no chapters.
- (2026-12-24) Skip recap, for "Recap" and "Previously on" chapters. `hm-skip`
  now carries a list, so a file can have a recap and an intro.
- (2026-12-24) AGENTS.md describes the workflow with the dev dashboard.
- (2026-12-24) Skip recap tested by the user on the dev PC (f964dd6, Dexter:
  Resurrection S1E10): good. Skip intro hasn't come up in a real episode yet.
- (2026-12-24) Release prep v0.5.0: play next (#54), the pinned mpv (#55,
  #56), the close button (#57), skip intro and recap, the review's fixes and
  real episode numbers (#58).
- (2026-12-24) v0.5.0 released (tag on 687d225, PRs #54-#59). Checked: the
  workflow green with its tests, the five files, latest.json, the download,
  and inside the installer the pinned mpv and the same button script.
- (2026-12-24) v0.5.0 on the HTPC, updated in the app from a test build: the
  countdown and the switch to the next episode work with Low spec, in about
  2 s. No warnings in its log. Silo S1E2 on the dev PC had no chapters
  either, so Skip intro still waits for a file that names its intro; the user
  will report when he finds one.
- (2026-12-24) Downloads: the highlight stays on its button (review
  2026-12-24 §1, branch v0.5.1/round-1). The page kept rebuilding its cards
  every 3 s; now a card stays and only its text changes. When the highlighted
  card goes away, nothing is highlighted until an arrow key: every button
  there stops or deletes something. Late answers no longer undo a newer state.
- (2026-12-24) The tests, audited for speed (the user's wish, left over from
  the refactor). Backend: 300 s to 31 s on GitHub's Windows machine. Nearly
  all of it was starting the app for each test: the certificate list, 0.15 s
  for each of its clients, and SQLite waiting for the disk after every
  statement. Then several processes, and waiting for events instead of fixed
  times. Two duplicates removed; three tests that checked too little fixed
  (one never tested what its name said: a Stop during the lookup). Each
  changed test was seen failing on broken code.
- (2026-12-24) Browser tests: 201 s of work to 59 s (113 s to 45 s for the
  whole run on 2 cores). They wait for what happens, and the app's own timers
  run on Playwright's clock. Half the logical cores (4 to 8) instead of a
  fixed 4, the longest first. No check lost; 67 of 70 deliberate breaks in
  the frontend were caught, and the other 3 changed nothing you could see.
- (2026-12-24) The user's build of v0.5.1/round-1 (e2813ad): Downloads fix
  good. Backend tests 6 s (were 120 s). Browser tests 53 s, because 7 of 20
  failed side by side and only passed alone. Cause, there since they first ran
  in parallel: the web server in run_all.py let 5 connections wait, and
  Windows refuses the next ones (Linux doesn't), so a page missed a script.
  Now 128. On GitHub's Windows machine, 8 at a time, three runs each: 7 to 12
  failures before, none after, 28 to 31 s.
- (2026-12-24) Audits of speed, release safety and data, then a round of
  fixes for 0.5.1 (branch v0.5.1/round-2). The HTPC was measured with a
  script at the TV: 0.5.0 shows Home 3.3-3.4 s after starting (4.1 s after a
  restart of the PC), idle, browsing and downloading a little lighter than
  0.3.0. A 4K film takes 2.5 GB, nearly all of it mpv's decoder and
  interpolation frames at 4K; that is a fixed size, so nothing was changed.
  - Start: the shell takes the port instead of connecting to it (was 750 ms),
    one TLS context for all clients, the backend takes its port first. The
    page's backdrop waits for the highlight to rest 150 ms.
    Measured on the HTPC (12-25): Home after 1.8 s instead of 3.35 s
    (docs/perf-baseline.md).
  - The shell starts the backend again when it dies (Defender killed it
    during that test, because the test was started from Windows+R).
  - Sync: what to push is decided row by row, so an episode watched offline
    no longer stays on one PC. Every doc is read once more after the update.
    The new doc is written before the old one is deleted. A doc of an
    unexpected shape skips only its title.
  - Downloads: free space is checked first, "Disk full" is said, and only
    video files are ever saved. mpv opens nothing but the file it was given.
  - Unmarking a season or show asks first.
  - Releases: signed in a job of its own, a trial run by hand, exact package
    versions, Python 3.14. The signing key is to be replaced (AGENTS.md).
  - Left for the next round: a daily copy of the database with automatic
    restore, Home from saved answers on the first start of the day, checks of
    the Drive folder.
- (2026-12-25) v0.5.1 prepared (PR #62 plus the Downloads highlight and the
  faster tests, #61). It carries the new public key 9347CB19A6B40168 and is
  signed with the old one. No newer release before both PCs run 0.5.1
  (AGENTS.md, "Changing the signing key").
- (2026-12-25) v0.5.1 released (tag on 356519b, PRs #61-#63), after a trial
  run of the new release job. Checked: published and latest, the signature
  fits the key in 0.5.0, the manifest's link downloads, and the installer has
  the pinned mpv, the Google client, Python 3.14.11 and the new public key.
  The HTPC updated in the app in about 15 s and played a film.
- (2026-12-25) The new signing key is in use: it is a secret of the `release`
  environment, limited to `v*` tags, and a trial run from the v0.5.1 tag was
  signed with it. The old key is deleted from GitHub. The user has the new
  one in his password manager, with a tested copy elsewhere. A trial run from
  main now stops at Sign, as it should.
- (2026-12-25) Release times: 12 min 23 s for 0.5.0, 11 min 7 s for 0.5.1,
  8 min 38 s for the trial run of the same commit. GitHub's machines differ
  that much from run to run; compiling Rust is most of it.
- (2026-12-25) v0.5.2/round-1, from the review of 2026-12-25 §1, §2 and §4:
  - A copy of the database every day, and the newest one put back when the
    file is missing or damaged (PLAN.md S24). It used to stop the start.
  - The first Home of the day no longer waits for expired TMDB answers. It
    shows the saved ones, fetches the new ones behind it, and refreshes
    Continue Watching once if something changed, without moving the highlight.
  - TorBox's 404 right after adding a torrent is one INFO line.

## Session endpoint (2026-11-11) — GitHub release pipeline

RESOLVED by v0.2.0 (2026-11-14): the workflow now builds, signs and
publishes the installer + updater artifacts + latest.json. Kept for history.

State: repo pushed to GitHub (`marcpelve/home-media`), branch `main`.
`v0.1.0` release is live with the NSIS installer (`.exe` only — no updater
artifacts). `v0.1.1` tag is pushed but the CI run is **stuck in queued**
(GitHub Actions `windows-latest` runner pool congestion; both run attempts
are uncancelable via API).

### What works
- `v0.1.0` release: `Home.Media_0.1.0_x64-setup.exe` downloadable from
  `https://github.com/marcpelve/home-media/releases/tag/v0.1.0`
- Workflow builds the full Tauri + PyInstaller bundle successfully
- `gh auth` credential flow resolved (repo-local `credential.helper` set to
  `!gh auth git-credential`)

### What's missing for a complete release (v0.1.1)
1. **Updater artifacts** — `tauri-action` needs `tagName` set to generate
   `.sig` + `.nsis.zip` + `.nsis.zip.sig` (the files the Tauri updater
   downloads for self-updates). `tagName: ${{ github.ref_name }}` is now in
   the workflow; untested because the run is stuck.
2. **Updater manifest** — `latest.json` (or equivalent) needs to be
   uploaded alongside the artifacts so the in-app updater can discover
   new versions. `includeUpdaterManifest: true` is set on tauri-action;
   the manifest file needs to be picked up in the upload step.
3. **Asset upload** — the workflow creates the release via GitHub API
   (`curl`) then uploads assets via `gh release upload`. This path is
   untested end-to-end (the v0.1.0 release was created manually after
   multiple workflow iterations).
4. **v0.1.1 CI run** — stuck in `queued` since 2026-11-11 ~20:18 UTC.
   Two run attempts (43095230132, 43096541945) both uncancelable.
   Next step: once GitHub clears the queue (or the runs time out),
   verify the build produces all 4 NSIS artifacts + manifest, and that
   the release + assets appear on GitHub.

### Workflow file state (`.github/workflows/release.yml`)
- PyInstaller backend: `pip install -r requirements.txt` (fixed from
  `pip install -e .`)
- Resources staging: `mkdir -p` before `cp` (fixed missing dir)
- tauri-action: builds + signs; `tagName` restored for updater artifacts;
  does NOT handle release creation/upload (silently skips)
- Release creation: `curl` to GitHub API (creates release)
- Asset upload: `gh release upload` with `--clobber`
- Asset filenames are version-aware: the upload step derives `VERSION`
  from the tag (`${TAG#v}`), so no per-version edits are needed (the old
  "hardcoded to 0.1.1" note is stale - resolved).

### To do when the queue clears
1. Check if v0.1.1 run completed or timed out
2. If timed out: delete tag `v0.1.1`, re-push to retrigger
3. Verify release has all 4 assets + manifest
4. Test the in-app updater: install v0.1.0, check for update -> v0.1.1
5. (Done) The workflow derives the version from the tag - no further
   parameterization needed.

## Clean-machine handoff (the one thing that can't be done here)
Copy one installer to a fresh Windows box (no prior Home Media install, no
dev tools) and verify:
1. NSIS: `desktop/src-tauri/target/release/bundle/nsis/Home Media_0.1.0_x64-setup.exe`
   (or MSI: `desktop/src-tauri/target/release/bundle/msi/Home Media_0.1.0_x64_en-US.msi`).
   Run the installer.
2. Launch "Home Media". Expect a brief "Starting..." then the home screen
   (Continue Watching / Trending / My Library). The sidecar binds :8790 in ~1-2s.
3. Offline library works with no .env (empty until you download content);
   Trakt shows "not connected" until you add a .env next to the installed
   backend and sign in.
4. Close the window. Verify the backend exits: `netstat -ano | findstr 8790`
   shows nothing, and no stray home-media.exe remains in Task Manager.
Expected: clean install -> app launches to home -> closing the window kills
the backend (port 8790 released).

## Session endpoint (2026-11-10) — superseded (see HANDOFF.md for the latest)
State: clean working tree. All servers spun down; unauthed test stack torn
down; scratch dir removed. 130/130 backend tests pass. dist/ synced with
src/.

Recent commits (branch trakt): a180bec (TMDB/Torbox in-app auth),
b38244f (hover/scroll pointer-moved guard — cleanly revertable),
24f971a (service health UI: 503 + top-bar dots + home note),
77d0064 (dots slow-blink), 6af3dbb (handoff docs).

Phase status: P0-P6 done; P7 packaging done pending the clean-machine
installer run (handoff above).

Next steps (corrected 2026-11-10 — verified against the code):
1. Clean-machine installer run (needs the user) — see the handoff above.

Done this session (Settings polish):
- Poster-cache size readout + Clear-cache button in Settings (GET /config,
  POST /config/clear-cache).
- Download dir defaults to <app>/data/downloads; posters to
  <app>/data/posters (decoupled from the download folder).
- Dropped: quality-pref (the source picker already surfaces quality/DV/HDR)
  and TMDB reviews (user declined).

Tabled (pending the user's own testing):
- (DONE since) Download-to-library UI — Watch/Download toggle in the source
  picker + a Downloads screen (progress, speed, cancel, Failed section).
- My Library end-to-end testing.

Resolved since the prior handoff:
- Source-picker quality sorting: done in coco_driver.py (quality desc
  4K>1080p, then Dolby Vision > HDR > no-HDR, then seeders/size;
  MIN_QUALITY_RANK=1080p drops sub-1080p).
- opencode version regression: gone — the installed binary reports 2.2.7.

## Decisions
- TMDB auth: v4 Read Access Token via an `Authorization: Bearer <token>` header (not the v3
  query-param key). Identical access, keeps the secret out of URLs, never
  expires. Cache TMDB data < 6 months (their terms).
- Local SQLite = source of truth for watch/library/downloads. Trakt = sync
  layer on top (degrades gracefully offline). Compliant with Trakt API Use
  Policy (local storage of the user's own watch history is permitted).
- Cocoscrapers standalone: fake the 4 Kodi modules (xbmc, xbmcgui, xbmcaddon,
  xbmcvfs) via kodi_stub.py; keep the library untouched.
- Python 3.14 (only version on this box).
- P0a before P0b: the backend is the brain and is verifiable without Rust.
- DB path is <repo-root>/data/home_media.db (config.py resolves 3 parents up
  from app/config.py). main.py creates it on startup via the lifespan.
- (2026-12-05) A title is (tmdb_id, type), never tmdb_id alone: in the DB
  (unique titles(tmdb_id, type); type on watch_progress and downloads), in
  sync docs, in API calls and in the frontend detail cache (detailKey).
  TMDB reuses numbers across movies and shows.
- (2026-12-05) mpv playback modes are launch options, kept as data in
  PLAYBACK_MODES (mpv.py). Exclusive fullscreen is the default because only
  it gives mpv the monitor's real vsync on a mixed-refresh PC. The window mode
  uses the copy model (--d3d11-flip=no) so mpv ignores the compositor's wrong
  feedback. Background: docs/playback-smoothness.md.
- (2026-12-05) mpv gets --screen (the app's monitor) but never --fs-screen,
  so fullscreen follows the window. mpv only reads screen and swapchain
  options at startup, so a change restarts it.
- (2026-12-05) The migration backs up the DB once before rewriting rows. Any
  future data-rewriting migration should do the same.
- (2026-12-05) Workflow: runtime experiments first, then a branch built and
  tested on the dev PC, and a PR only after the user confirms. Commits under
  the user's name with no AI attribution lines.
- (2026-12-05) Unmarking keeps the watch_progress row (completed 0, position
  0, fresh updated_at) instead of deleting it: Drive sync merges rows
  last-write-wins and never deletes, so a deleted row would come back from
  another device's doc. Continue Watching ignores such rows.
- (2026-12-05) Continue Watching = "up next": after the furthest completed
  episode, an unfinished later one, else the next aired episode (TMDB
  last_episode_to_air). Ordered by when you watched (completed_at), not by
  updated_at, which a Trakt import sets to the import time.
- (2026-12-05) Holding Enter (1.4 s, HOLD_MS) on a card opens its context
  menu, like Kodi; a short press activates on key release. A poster card's
  menu acts on the whole title, never an episode.
- (2026-12-05) "Remove from Continue Watching" is local to the device
  (continue_hidden table), not synced, for now.
- (2026-12-05) The in-app updater stops the backend between download and
  install (install_update in lib.rs): on Windows the plugin exits the app
  with std::process::exit right after starting the installer, so the
  window-close cleanup never runs.
- (2026-12-05) Several fixes for one test round ship as one PR (the release
  branch): separate fix branches all touch STATE.md and conflict on merge.
- (2026-12-07) The power button quits through a shell command (quit_app in
  lib.rs) instead of turning on withGlobalTauri plus the window-close
  permission: app commands need no capability, and the frontend keeps one
  way into the shell (tauriInvoke). The quit sync is a full POST /sync,
  capped at 15 s so an offline PC still quits.
- (2026-12-07) v0.3.0 decisions (details in PLAN.md S17.2): one-click Play
  with a fallback choice (source list or next source, up to 3); 30-minute
  source cache keyed strictly by (tmdb_id, type, season, episode);
  original-language audio for non-English titles with subtitles only when
  the audio isn't English; progress tracking in the backend, watched at 90%;
  Settings in five categories, kept per PC; Home lookups capped at 4
  concurrent for low-end hardware.
- (2026-12-08) Leaving the app (power button or X) pushes only the titles
  changed on this PC this session, never a full sync: a full sync reads
  every title from Drive first (7 s on the dev PC), and a whole-doc push of
  an untouched title could overwrite newer progress from the other PC.
  Sync now and the 5-minute loop still do the full sync.
- (2026-12-08) mpv language options are set over IPC on every /play, not
  as launch options (the plan said BASE_ARGS): an option the bundled mpv
  rejects at launch stops it from starting, a rejected property is only
  logged. A title's original language comes from the cached TMDB details
  however old (it never changes), else a lookup capped at 3 s.
- (2026-12-08) Settings keys: Up/Down within a card, Left/Right between
  cards (the user's choice after testing; stepping through every control
  with Left/Right meant walking the whole card to reach the next one).
- (2026-12-08) HDR: the app switches Windows HDR on for HDR videos and off
  afterwards (the user wants Kodi's behaviour; Windows HDR stays off for
  the desktop). It never switches off an HDR it didn't switch on. The
  switch happens once the first frame plays (about 2 s in), which costs
  about a second of dropped frames while the display changes mode.
- (2026-12-08) No tests in the release workflow (review 2026-12-08 §1):
  every release is built with build-test.bat first, which runs the backend
  and browser tests. Keeping HDR on between back-to-back HDR files (§2) is
  skipped while there is no autoplay of the next episode.
- (2026-12-09) Anime seasons are display-only: TMDB's "Seasons" episode
  group gives the real seasons; storage, sync, dedupe and delete stay in
  TMDB numbering. Downloads are named by the real numbers. The layout
  choice syncs from the start. Season names show as a subtitle in the
  season list and as a heading over the episodes, only when they say more
  than "Season N".
- (2026-12-09) Anime sources come from nyaa's RSS search (the probe found
  it answers in every naming style); TorBox's Search API and AnimeTosho
  don't resolve on the dev PC's network. bitcq, mediafusion and
  Cocoscrapers' own nyaa (all categories, French included) are off.
- (2026-12-09) Download season: a backend job, two downloads at a time, up
  to 3 sources an episode, one more try once its downloads finish. No
  season-pack downloads (the user's choice).
- (2026-12-09) The picker row: Download and Watched groups; no Mark episode
  button (the episode's menu has it); episode cards are selected after a
  250 ms rest.
- (2026-12-09) Later releases: 0.5.0 is play next and skip intro (a
  bundled mpv Lua script draws the buttons; auto-play on by default, 10 s
  countdown, "Still watching?" after 2 episodes in a row; HDR kept only
  when the next file is HDR too). 0.6.0 is a refactor and workflow
  release: tests in GitHub Actions (now wanted), main.js split by area.
  No more anime sources for now; same-release-group preference not needed.
- (2026-12-09) Anime tab: anime = Animation + Japanese (seasons.is_anime),
  so Solo Leveling counts and Korean, Chinese and western animation stay
  under TV. Tabs All / Movies / TV / Anime with All / Shows / Movies under
  Anime, on Home, Search and Library; each screen remembers its tab. 0.4.1
  shipped first with the tested fixes.
- (2026-12-10) The Google OAuth app is published so sign-ins don't expire
  after 7 days. It stays free: drive.file needs no verification, and the
  required home page, privacy policy and terms live on GitHub Pages
  (gh-pages), with no contact email.
- (2026-12-10) Drive asks only for drive.file (the user: "narrow the access
  if the experience doesn't change"). The OAuth client must not change.
- (2026-12-10) Recommendations move from Trakt to TMDB, built from the local
  watch history: Trakt stopped receiving history when sync moved to Drive.
  Two rows at the bottom of Home, "Recommended for You" then "Because You
  Watched X" last (the user's choice of both). Trakt stays for the one-time
  import only.
- (2026-12-19) "Because You Watched" is per tab (the user, round 1 testing:
  "in movies, the last movie. In tv shows, the last tv show, and then
  anime").
- (2026-12-19) Low spec HDR is a setting, off by default, not automatic: the
  dev PC keeps gpu-next; the user turns it on per PC ("a low spec mode for
  hdr on an sdr screen", keeping the existing behaviour as the other
  option). It keeps display-resample + interpolation (smooth at the HTPC's
  30 Hz) and falls back to video-sync=audio only for sustained late
  frames; the user pointed out that the renderer switch, unpausing and
  seeking each hitch once.
- (2026-12-19) The user tests v0.4.3's Low spec with the release itself
  rather than a branch build.
- (2026-12-23) The refactor and tests in GitHub Actions moved from 0.6.0
  into 0.4.5, ahead of 0.5.0, so play next is built with tests on every
  push. 0.6.0 is repurposed for UI/UX improvements; the user gives the
  details later. This replaces the 0.6.0 entry of 2026-12-09.
- (2026-12-23) The Google client ships with the app, from repository secrets,
  instead of being typed in on each install. It's a "Desktop app" client,
  which Google treats as public. The secret still stays out of the public
  repo and out of chats: bots pick such things up, and Google could disable
  the client, which would stop sync on every PC.
- (2026-12-23) 0.6.0 is UI/UX improvements; the refactor planned for it is
  in 0.4.5.
- (2026-12-24) Now Playing: the user isn't sure the screen is still needed. It
  was a placeholder for a player embedded in the app, which he no longer
  wants (it could undo the playback tuning). Don't put work into it until he
  decides.
- (2026-12-24) Skip intro and Skip recap use the file's own chapters only, no
  online database (the user's choice). IntroDB and TheIntroDB each had an
  intro time for about 60% of 148 of the user's episodes, disagreed by more
  than 10 s for 13 of the 74 both had, and are thin for new, smaller shows.
- (2026-12-24) 0.6.0: 2 px more on all text (the user). The rest of the UI/UX
  list is his to pick from (docs/review-2026-12-24-v0.5.0.md).
- (2026-12-24) The user has no copy of the update signing key, only GitHub
  has it. 0.5.1 brings a new public key and is still signed with the old one;
  the releases after it use the new key, which the user keeps himself.

## Already tried / didn't work
- Delegating P0a to opencode: it wrote all files and passed 3 tests, but wedged
  on a FOREGROUND `uvicorn` start (the command never returns). Killed the server
  PID and the run, then verified (pytest, /health, DB) and committed/merged
  myself. Lesson: a task spec that starts a server must say "start it in the
  background and kill it after checking".
- P0b `cargo build` compiled all 445 deps then failed at the end: Tauri on
  Windows requires `icons/icon.ico` (the scaffold only made icon.png). Wrapped
  the PNG in a valid ICO container (PNG-in-ICO) and re-ran - deps were cached,
  so the re-build was 18s. The native build needs the MSVC env sourced
  (vcvars64.bat); drive it via a .bat file, not a bare `cargo build`.
- Running `opencode run` as a FOREGROUND terminal command hits the 180s Hermes
  timeout and gets killed (happened twice on P1). Launch it with
  background=true. Partial work survives on disk, so a killed run can be
  continued - the P1 code and tests were complete by the time of the kill; I
  just re-verified (pytest) and committed.

- (2026-12-05) mpv "Kodi-style" window (video-sync=audio, swapchain-depth=1):
  least smooth of all modes (it presents each frame once, so one missed
  compositor deadline is a visible hitch). Removed.
- (2026-12-05) mpv video-sync=desync (system clock, like Kodi): no visible
  change, which ruled out the audio clock as the cause.
- (2026-12-05) Interpolation on vs off in the window mode: no visible
  difference to the user; left on.
- (2026-12-05) A stopgap for the TMDB collision (only let a write change a
  title's type when watch history backs it; f7ebd2b) was replaced the same day
  by the full (tmdb_id, type) identity; a single row per id can't hold both
  titles.
- (2026-12-05) This session's sandbox couldn't delete GitHub branches or run
  PowerShell, and a terminal can't be typed into via computer use, so
  PC-side git work went through double-click .bat/.ps1 scripts that print a
  plan and ask before acting.
- (2026-12-05) Trakt import tests built their fixtures from the parser's
  assumptions (show inside episode, played_at), so they passed while every
  real episode was skipped. Fixtures now copy Trakt's documented response
  (REAL_HISTORY). Build API fixtures from the API's docs or a captured
  response, never from the code under test.
- (2026-12-05) Torbox resolve polled the plain `mylist`, which Torbox serves
  from a server-side cache, so a just-added torrent never appeared within
  the 6 s wait: every source not already in the account failed. Poll by the
  torrent id createtorrent returns, with bypass_cache=true.
- (2026-12-05) Fork-per-fix branches each added a STATE.md entry at the same
  place, so they conflicted when combined. Shipped as one release PR.
- (2026-12-05) This session's GitHub access returned 403 on a tag push, and
  appends a "Generated by Claude Code" footer to PRs it opens or edits (the
  user deletes it in the browser). The user pushes release tags.
- (2026-12-07) Closing the window from JavaScript: window.__TAURI__ is
  undefined (withGlobalTauri off) and window.close() is ignored by WebView2
  on the main window. Use the quit_app shell command.
- (2026-12-07) `gh pr create` fails from this session (GraphQL is blocked);
  open PRs with `gh api repos/marcpelve/home-media/pulls`.
- (2026-12-08) `git stash` while running parallel worktrees: the stash is
  shared by every worktree of the repo, so a stash in one track was popped
  in another. Swap files with cp or `git show HEAD:<path>` instead.
- (2026-12-08) Running scripts\build-test.bat from inside the test
  worktree (C:\ai\repos\home-media-test): step 1's checkout replaced the
  running script, cmd carried on mid-line in the new version, opened the
  log in Notepad and printed BUILD OK without building. It now refuses;
  run it from the main checkout.
- (2026-12-08) Assuming tests never run on Windows: build-test.bat runs
  them on the dev PC. An off-Windows assertion stopped the first HDR build
  (so the user tested the previous build and saw no HDR lines), and
  zoneinfo needs tzdata there. Tests must pass on Windows and Linux; the
  conftest keeps the app's HDR switcher off real displays.

- (2026-12-09) A test fixture invented a season name ("Second Summer") that
  TMDB doesn't have, so the heading test passed while the real Blue Box
  page showed nothing. Use real data (scripts/anime_survey.py output).
- (2026-12-09) pool.map for parallel reads: its results iterator stops at
  the first exception, so every later item raised StopIteration. Use one
  future per item when items may fail.
- (2026-12-09) Four browser tests at once on the dev PC made
  smoke_context_menu miss a 10 s wait; fixed waits are fragile under load
  (run_all.py now reruns a failed test alone).
- (2026-12-10) Publishing the OAuth app with the full Drive scope: Google
  flagged it for verification (restricted scope). Narrowed to drive.file.
- (2026-12-10) Google's Publish button stays grey until the Branding page
  has home page, privacy and terms links on an authorized domain;
  placeholder links don't pass.
- (2026-12-10) httpx's default 5 s timeout for Drive reads: a sync lost 4
  titles to ReadTimeout. Now 15 s and one retry.
- (2026-12-19) HDR on the HTPC's SDR screen (4K30 TV, gpu-next): tried in
  mpv's console, one at a time: hdr-compute-peak=no (no change),
  interpolation=no (slightly better), apply-profile fast (much better, still
  short), video-sync=audio and gamut-mapping-mode=clip (a few % each).
  gpu-next's conversion stayed at 28-44 ms a frame. vo=gpu was the fix,
  but only with the fast profile, and video-sync=audio or the cheap redraws
  the fast profile allows (vo=gpu alone: ~20 ms per redraw). Details:
  docs/playback-smoothness.md.
- (2026-12-19) Commits with marc.pelve@gmail.com: GitHub refuses the push
  (GH007, the account's email is private). Use
  8886099+marcpelve@users.noreply.github.com.

## Blockers / notes
- Tauri CLI installed (npm -g @tauri-apps/cli, v2.12.4) and on PATH.
- Trakt auth uses Device Code Flow (no client_secret - deprecated by Trakt).
  Needs a free trakt.tv app (client_id) registered with a verified GitHub
  account; the user enters a code once per machine. Details in PLAN.md.
- Python is 3.14 (not the 3.11 the plan assumed). RESOLVED in P2: pyaes
  installs fine; cfscrape (pip AND the bundled copy) breaks on 3.14's modern
  urllib3 (removed DEFAULT_CIPHERS) - fixed with a shim in kodi_stub.py that
  restores DEFAULT_CIPHERS before import. cfscrape is only ever imported as the
  bundled submodule (cocoscrapers.modules.cfscrape), so no top-level cfscrape
  is needed (the broken pip one was uninstalled).
- (2026-12-05) All phase worktrees (p0a, p0b, p1, p2, mpv) and their branches
  are removed, as is the leftover home-media-torbox folder (no longer a
  worktree) and the torbox branch. On the dev PC: the main checkout
  C:/ai/repos/home-media, plus C:/ai/repos/home-media-test, the test
  worktree scripts\build-test.bat creates and reuses (keep it: it saves a
  full Rust rebuild per test build).
- mpv binary lives at C:/ai/mpv/mpv.exe (v0.42.0, portable with DLLs in
  C:/ai/mpv/mpv/). config.py `mpv_path` defaults to it.
