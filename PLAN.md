# home-media - Design & Build Plan

A lightweight, purpose-built native media app to replace Kodi.
Netflix-style browsing, Cocoscrapers source-finding, Torbox resolve + offline
download, mpv playback, Trakt tracking with a local source-of-truth fallback.
Targets: 2 Windows machines.

Status: BUILT. P0-P7 done and the S16 cloud-sync migration is complete;
released through v0.3.0 (2026-12-08; S17 below, as built in S17.9). Live progress: STATE.md /
HANDOFF.md / PROGRESS.md.
Sections below are the original design; "As built" notes mark where the
implementation differs.

------------------------------------------------------------------------
## 1. Goals

- Replace Kodi + Umbrella + Arctic Fuse 3 + Torbox addon with one light app.
- Netflix-like home: Continue Watching, Trending, Your Movies/TV, hero.
- One-click play: sources ranked + auto-resolved, no addon dialog juggling.
- Offline: download a title to local disk for offline playback.
- Tracking: local source of truth + Trakt sync across the 2 machines.
- Light footprint: a small native desktop app, not a media-server monolith.

## 2. Non-goals

- Not a general media server / not a multi-user backend.
- Not mirroring or redistributing any third-party catalog (see API policy in S8).
- Not a Linux/macOS build (Windows only, for now).
- Not a torrent client - all torrent resolution goes through Torbox.

## 3. Core design principles

1. Be a good API citizen. Read each provider's rate limits + policy. Cache
   aggressively, de-duplicate requests, honor 429 Retry-After with backoff +
   jitter. Never loop-retry. Keep traffic proportionate to real usage.
2. Local is the source of truth. The local SQLite DB owns watch progress,
   library, downloads, and settings. Cloud APIs (Trakt) are a sync/backup
   layer that degrades gracefully when offline or unauthenticated.
3. Offline-resilient. The app must be usable with no network (play local
   downloads, browse local library) and survive API outages / lost auth.
4. One scoped change at a time. Each build phase is a separate git worktree +
   one fresh `opencode run` (see S13).

## 4. Tech stack (final)

- Frontend: Tauri (Rust + system webview) + React + Tailwind. One small native
  .exe per machine, native window, spawns/controls the local backend + mpv.
  As built: Tauri v2 with a vanilla JS/CSS frontend (desktop/src/, no
  framework or bundler) - lighter, and nothing needed React. The backend
  (not the shell) spawns mpv.
- Backend: Python 3.11 (as built: 3.14, in CI too since 0.5.1), FastAPI (async), SQLite (stdlib sqlite3). Runs as a
  local service bound to 127.0.0.1.
- Scrape: Cocoscrapers (standalone, see S8.4) -> best {hash, magnet, quality,
  size, seeders}.
- Resolve: Torbox API (official Python SDK / direct REST) -> direct stream URL
  or direct file URL (for download).
- Playback: mpv over JSON IPC (local socket). Plays a URL (online) or a local
  file path (offline).
- Track/sync: Trakt API (OAuth) + local DB source of truth.
  As built: superseded by S16 - Google Drive per-title files + local DB;
  Trakt is a one-time history import.
- Browse/metadata: TMDB (v3 API key) for posters, titles, years, genres,
  trending, search, reviews.

## 5. Architecture

Components:
- Tauri shell (Rust) - native window, UI, process management (spawns backend
  as a sidecar .exe, spawns mpv). (As built: mpv is spawned by the backend,
  not the shell. The shell's commands are check_for_update, install_update,
  app_get_version, open_url and, since v0.2.6, quit_app: the power button
  saves progress, stops mpv and syncs through the API, then quit_app stops
  the backend and exits. The window's X stops the backend without a sync.)
- FastAPI backend (Python) - the brain: metadata, scrape, resolve, download
  manager, watch tracking, Trakt sync, mpv IPC.
- SQLite - local source of truth (see S7).
- mpv - child process, JSON IPC over a local socket.

Data flow (one play):
  1. UI browses a TMDB/Trakt row, user picks a title.
  2. UI -> backend POST /sources for the title.
  3. Backend calls Cocoscrapers -> ranked source list; caches it.
  4. User picks a source (or auto-best). UI -> backend POST /resolve {hash}.
  5. Backend: Torbox checkcached -> createtorrent (if not cached) -> requestdl
     (file URLs) or stream (stream URL). Caches debrid state.
  6. Backend -> mpv (JSON IPC) play the direct URL (online) or local file.
  7. Backend writes watch progress to local DB immediately (source of truth).
  8. Sync job pushes to Trakt when online -> other machine picks it up.

Offline play: same as above but step 5 uses requestdl to download the .mkv to
disk first (download manager), then step 6 plays the local file.

## 6. Repository layout

As built: the frontend lives in desktop/ (src/ = index.html,
styles.css and one .js file per area, split out of main.js in v0.4.5;
src-tauri/ = Rust shell), not frontend/. The backend also has
storage.py, drive_auth.py, library.py, config.py and routers/. Also
PROGRESS.md, HANDOFF.md and .github/workflows/release.yml at the root.

  home-media/
    PLAN.md                 this file
    AGENTS.md               conventions for AI-assisted work in this repo
    STATE.md                multi-session state (updated as phases progress)
    README.md               human overview
    .gitignore              secrets, venv, build artifacts
    frontend/               Tauri + React + Tailwind
      src/
        main.ts
        App.tsx
        screens/            Home, Search, TitleDetail, Downloads, Settings
        api/                typed client for the backend REST API
        state/              app state (rows, selected title, downloads)
      src-tauri/            Rust shell + sidecar/process management
    backend/
      app/
        main.py             FastAPI app + router wiring
        db.py               SQLite schema + access
        tmdb.py             TMDB client (cached)
        trakt.py            Trakt client (OAuth + sync, cached)
        torbox.py           Torbox client (resolve + download)
        coco/               Cocoscrapers (vendored, untouched) + kodi_stub.py
        coco_driver.py      builds data dict, calls source.sources(), ranks
        mpv.py              mpv JSON IPC wrapper
        downloads.py        download manager (queue, progress, resume)
        watch.py            watch progress (local source of truth)
        sync.py             Trakt sync engine (push/pull, backoff)
      config/               local config (gitignored)
    data/                   runtime data dir (SQLite, cache, downloads) - gitignored

## 7. Data model (SQLite, local source of truth)

  titles(id PK, tmdb_id, imdb_id, type[movie|tv], title, year, poster_path,
         backdrop_path, overview, runtime, genres JSON, first_air_date,
         status, added_at, updated_at)
  episodes(id PK, title_id FK, season, episode, title, overview, runtime,
           still_path, air_date)
  watch_progress(id PK, title_id FK, season NULL, episode NULL,
                 position_ms, duration_ms, completed, completed_at,
                 updated_at)               -- LOCAL SOURCE OF TRUTH
  sources_cache(id PK, title_id FK, hash, quality, size_gb, seeders,
                provider, scraped_at)       -- avoid re-scraping
  debrid_state(hash PK, cached, torbox_added, added_at, note)
  downloads(id PK, title_id FK, episode NULL, hash, file_path, size_bytes,
            status[queued|downloading|done|failed], progress, created_at,
            completed_at)
  trakt_sync(last_sync_at, pending_count, last_error)
  settings(key PK, value)

As built (v0.2.3, 2026-12-05):
- A title's identity is (tmdb_id, type). TMDB numbers movies and TV shows
  separately, so one id can be two titles: tv 79744 is The Rookie, movie
  79744 is Susanna tutta panna. There's a unique index on
  titles(tmdb_id, type).
- watch_progress and downloads have a `type` column. Their `title_id` holds
  the TMDB id, not titles.id (the REFERENCES clause is historical), so
  (title_id, type) names the title.
- titles and watch_progress have `device` (sync, S16). trakt_sync is unused
  since S16, and episodes and sources_cache are unused.
- Migrations live in db.py and run on every start, idempotently.
  _migrate_type_identity backs the DB up to <db>.pre-type-identity.bak before
  its one-time rewrite.

As built (v0.2.5, 2026-12-05):
- Unmarking something watched keeps its watch_progress row with completed=0,
  completed_at NULL, position_ms 0 and a fresh updated_at. Sync merges rows
  last-write-wins and never deletes, so the newer "unwatched" row wins on
  every machine (a deleted row would come back from another device's doc).
  A row that is neither completed nor started counts as no progress.
- Re-marking an already-watched item keeps its completed_at (the watch date
  Continue Watching orders by).
- continue_hidden(title_id, type, hidden_at): titles removed from Continue
  Watching by hand. Local to the device, not synced. A title comes back once
  it has watch activity newer than hidden_at.
- Continue Watching (GET /watch) is "up next": per show, the furthest
  completed episode (specials ignored) is where you're up to; the card
  resumes an unfinished later episode, else the next aired one (TMDB seasons
  + last_episode_to_air, so announced episodes don't count). A show drops out
  once you're caught up. Cards are ordered by when you watched (completed_at,
  else updated_at), because a Trakt import stamps updated_at with the import
  time.

Watch tracking model (the key requirement):
- Every play/resume writes watch_progress to the local DB immediately. This
  is authoritative and works fully offline.
- A sync job (on change + periodic) pushes local changes to Trakt (POST
  history) and pulls Trakt watched/progress for the other machine, merging
  (union of watched; max progress per item; last-write-wins on ties).
- If Trakt is down or unauth: local keeps working; sync queue retries with
  backoff when the connection/auth returns. Nothing is lost.
- Compliance: storing the user's OWN watch history locally is explicitly
  permitted by Trakt's API Use Policy. We do NOT mirror Trakt's catalog
  (our catalog comes from TMDB).

## 8. API integrations (endpoints, limits, caching, policy)

### 8.1 TMDB (metadata)
- Auth: v4 Read Access Token sent as `Authorization: Bearer <token>` (free,
  from the TMDB account API settings page). This is TMDB's stated default;
  it gives identical access to the v3 api_key for all public reads, works on
  both /3/ and /4/ endpoints, and keeps the credential out of URLs (so it is
  not logged/cached/shared by proxies, CDNs, or history) - the least
  intrusive option. It never expires (do NOT regenerate it, which would
  invalidate the old one). We do NOT need the v4 user-access-token OAuth
  handshake - that is only for TMDB account features (watchlist/favorites/
  ratings), which we don't use; tracking is Trakt + local.
- Caching terms: TMDB forbids caching any TMDB data longer than 6 months.
  Our TTLs (days) are comfortably within that.
- Rate limits: legacy hard limits disabled; upper bound ~40 req/s against
  bulk scraping. Be conservative: cache + de-dupe.
- Caching:
  - Static metadata (title details, genres, posters) -> cache in SQLite
    `titles` with a long TTL (days); revalidate on demand.
  - Images -> download to local disk (cache dir) and serve locally; do not
    re-fetch. TMDB image CDN URLs are stable.
  - Trending/search -> short TTL (minutes) in-memory/DB.
  - Home doesn't wait for expired answers (after v0.5.1,
    `tmdb.saved_answers_first`): one that expired up to 7 days ago is used at
    once, and the new one is fetched behind it, 4 at a time. `GET /watch` says
    how many (`refreshing`), `GET /watch/refreshed` when they're here (`done`,
    `changed`), and the page then refreshes Continue Watching once, without
    moving the highlight. The other rows are new the next time Home is drawn.
    Everything else (a title's page, search, play next) waits for the new
    answer.
- Best practice: batch by ID, reuse cached rows, never hammer the API.

### 8.2 Trakt (tracking + sync)
- Auth: OAuth 2.0 with NO client_secret. Trakt deprecated client_secret for
  user sign-in (server-to-server only; future apps may not get one). Register
  a free app at trakt.tv (needs a verified GitHub account) -> client_id only.
  - Flow: Device Code Flow (the fit for a desktop media center with no public
    https callback): POST /oauth/device/code -> show user_code +
    verification_url; user enters the code in a browser; poll POST
    /oauth/device/token at the returned interval until 200. No redirect_uri,
    no client_secret.
  - (PKCE Authorization Code Flow is Trakt's other no-secret option, but it
    requires an https:// redirect_uri and explicitly discourates
    localhost/custom schemes - the wrong shape for a local desktop app.)
  - Host: auth.trakt.tv (migrated from api.trakt.tv; enforced Feb 1 2027).
  - Tokens: access_token (7 days) + refresh_token stored locally per machine.
    Refresh tokens are SINGLE-USE: each refresh returns a new access+refresh
    pair and invalidates the old refresh token, so always rotate the stored
    tokens. Pre-migration (mid-July 2026) refresh tokens are dead - the user
    authorizes once per machine.
  - Same Trakt account on both machines -> watched history syncs through
    Trakt (each machine scrobbs to / pulls from the same account).
- Rate limits (current, from official docs):
  - Authed GET: 500 calls / 5 min.
  - Authed POST/PUT/DELETE: 1 call / second.
  - Unauth GET: 500 / 5 min (per client_id + IP).
- 429 handling: read Retry-After, pause; if absent, exponential backoff with
  jitter, bounded retries. Log X-Ratelimit + Retry-After for debugging.
- Endpoints used:
  - POST /users/{id}/items/history        mark watched (movie/episode)
  - GET  /users/{id}/movies/watched       watched movies
  - GET  /users/{id}/shows/{id}/episodes/watched
  - GET  /users/{id}/progress             continue-watching (in-progress)
  - GET  /users/{id}/watchlist           watchlist
- Caching: cache responses; images MUST be cached (policy requirement).
- As built (S16 / v0.2.4): Trakt is a one-time import of
  /users/{u}/history (paged, 100 per page). An episode item carries `show`
  next to `episode`, not inside it, and dates the play in `watched_at`:
  `{"watched_at", "type": "episode", "episode": {"season", "number"},
  "show": {"ids": {"tmdb"}}}`. Test fixtures copy that shape (REAL_HISTORY in
  test_trakt.py).
- Policy: do NOT scrape/mirror Trakt's catalog; local storage of the user's
  own watch history/ratings/lists is allowed. Requests come from each device
  directly (no shared proxy backend).

### 8.3 Torbox (resolve + download)
- Auth: Bearer API key. Base https://api.torbox.app, version v1.
- Rate limits (from OpenAPI spec):
  - General: 300 req/min per token.
  - POST /torrents/createtorrent: 60/hr for UNCACHED torrents, 300/min if
    already cached. -> Always checkcached first; only createtorrent when
    needed; cache debrid_state locally so we don't re-add.
- Flow:
  - GET  /torrents/checkcached {hash}     is it in debrid?
  - POST /torrents/createtorrent {hash}   add to debrid (if not cached)
  - GET  /torrents/requestdl {id}         direct HTTP file links (DOWNLOAD)
  - POST /stream/createstream + GET /stream/getstreamdata   (STREAM)
- Download-to-disk: requestdl returns direct file URLs; the download manager
  fetches the .mkv to local disk with progress + resume (HTTP Range).
- Caching: debrid_state (cached/added) in SQLite to avoid redundant calls.
- As built (v0.2.4): resolve = checkcached -> find in account (mylist with
  bypass_cache=true) -> createtorrent if absent -> poll the returned
  torrent_id (`mylist?id=&bypass_cache=true`, ~15 s) until it lists files.
  The plain mylist is served from a server-side cache, so a just-added
  torrent never showed up in the old 6 s poll. Torbox's error codes become
  readable reasons in the response's `error`; network failures give
  "Couldn't reach Torbox". The file is picked by season/episode (SxxEyy or
  8x09 in the file name, samples skipped), else the largest video. A torrent
  without a video file gives an error, and a download is refused unless its
  file name ends in a video extension (since v0.5.1).
- Disk space (since v0.5.1): a download starts only if it fits next to what
  the running ones still need, with 2 GB to spare; else POST /downloads
  answers 507 with a `detail` to show, and a season download stops there. One
  that fills the disk anyway ends as "Disk full" and keeps its partial file,
  minus the last 256 MB. A row that says it's running without a task counts
  as failed.

### 8.4 Cocoscrapers (standalone) - the P1 spike
Verified from source (v1.0.32): it is pure Python. The ONLY files that touch
Kodi (`xbmc*`) are:
  - modules/control.py   (xbmc, xbmcgui, xbmcvfs, xbmcaddon) - NEEDED
  - modules/log_utils.py (import xbmc inside log funcs)            - NEEDED
  - service.py, windows/base.py, prowlarr.py                      - NOT imported
Everything else (client.py, source_utils.py, cache.py, dom_parser.py,
undesirables.py, and all sources_cocoscrapers/torrents/*.py) is stdlib +
pip (cfscrape, pyaes) with zero Kodi imports.

Approach (lowest risk - keep Cocoscrapers UNTOUCHED):
- Provide a `kodi_stub.py` that installs fake `xbmc`, `xbmcgui`, `xbmcaddon`,
  `xbmcvfs` modules into sys.modules BEFORE importing cocoscrapers:
  - xbmcgui.Window(10000) -> obj with getProperty/setProperty/clearProperty
    backed by an in-memory dict.
  - xbmcgui.Dialog / DialogProgress / WindowXMLDialog / ListItem /
    ControlProgress -> no-op objects; NOTIFICATION_* constants.
  - xbmcaddon.Addon('script.module.cocoscrapers') -> getAddonInfo('path' /
    'profile') return local dirs; getSetting/setSetting -> a local settings
    store (JSON) with sensible defaults (providers enabled).
  - xbmc: log() -> stdlib logging; Monitor -> no-op; getCondVisibility ->
    False; getInfoLabel -> ''; executebuiltin/executeJSONRPC -> no-op;
    sleep(ms) -> time.sleep(ms/1000).
  - xbmcvfs: translatePath -> identity; exists/delete/mkdir/mkdirs/File/
    rename -> os-based.
- pip install: cfscrape, pyaes.
- Driver (`coco_driver.py`): build the `data` dict from our metadata and call
  `source.sources(data, hostDict={})` per enabled source, then aggregate,
  filter (already done inside), dedupe by hash, and rank by (quality, seeders,
  size). Return ranked [{hash, magnet, quality, size, seeders, provider}].
- data dict:
  - movie: {title, year, imdb, aliases}
  - tv:    {tvshowtitle, season, episode, imdb, aliases, year}
- hostDict: pass {} (empty) - we don't use Kodi's host whitelist.

Acceptance (P1): given a real movie/episode, the driver returns a non-empty
ranked list of {hash, magnet, quality, size, seeders} without Kodi installed.

### 8.5 mpv (playback)
- Spawn mpv as a child process with `--input-ipc-server=<local socket>`.
- JSON IPC commands: load, play/pause, set position, get_property
  (time-pos, duration, pause), quit.
- Play either a direct URL (online) or a local file path (offline).
- Read back time-pos periodically -> update local watch_progress.
- Respawn on crash; health-check the socket.

As built (v0.2.3, 2026-12-05), see docs/playback-smoothness.md:
- One mpv process is spawned on demand (`--idle`, a named-pipe IPC server)
  with BASE_ARGS (`--hwdec=auto-safe --fs`, and since v0.5.1 `--ytdl=no
  --access-references=no`), the chosen playback mode's
  options, and `--screen=<app's monitor>`:
  - `exclusive` (the default): `--d3d11-exclusive-fs=yes`,
    `--video-sync=display-resample`, `--interpolation`, `--tscale=oversample`.
  - `windowed-resample`: `--d3d11-exclusive-fs=no`, `--d3d11-flip=no`,
    display-resample, interpolation, `--swapchain-depth=1`.
- The app's monitor is found by backend/app/display.py: the Home Media
  window's monitor, as an EnumDisplayMonitors index, which is what mpv's
  --screen means on Windows. --fs-screen isn't passed, so fullscreen follows
  the window.
- mpv is restarted when the monitor or the mode changes, because it reads
  both only at startup.
- Progress is saved by the Now Playing screen (an autosave every 10 s of
  playback, plus Stop or mpv closing) through POST /play/progress. The backend
  uses the live position, else MpvClient.last_position, and never stores a
  missing position. Moving tracking into the backend is open (review
  2026-12-05 §4.1).

## 9. Backend API surface (local FastAPI, 127.0.0.1 only)

As built: routes are grouped by router without an /api prefix - /tmdb,
/sources (scrape + resolve + Torbox auth), /downloads, /play, /watch,
/library, /trakt (auth, status, import), /sync, /drive, /settings,
/config, /health, /mpv (0.5.0). Since v0.2.3, every route that takes a title id also takes
`type` (movie|tv), as a query parameter or a body field. It's optional for
older clients; when it's missing, title_identity.resolve_type infers it.
PUT /settings accepts `playback_mode`, validated against PLAYBACK_MODES in
mpv.py, and `trakt_dot_dismissed` ("1" or ""; removed in v0.4.3 with the
dot). Added in v0.2.4-v0.2.5:
- POST /sources/resolve takes optional `season`/`episode` (picks the file
  from a pack) and returns `file_name` and a readable `error`.
- POST /watch/complete takes `episodes` (a list, for one season) as well as
  `episode` / `whole_season` + `episode_count`.
- POST /watch/uncomplete: same body, plus `whole_show`; clears completed and
  position for a movie, episodes, a season or a show.
- GET /watch/progress/{id}/watched: a show's watched episodes by season.
- POST /watch/hide {title_id, type}: remove from Continue Watching.
Added in v0.2.6:
- POST /sync takes an optional `reason` query parameter ("quit" from the
  power button; anything else is logged as "manual") and logs its result
  to backend.log.
The original sketch:

  GET  /api/titles/{type}/trending
  GET  /api/titles/continue-watching
  GET  /api/titles/library
  GET  /api/search?q=
  GET  /api/titles/{id}
  POST /api/titles/{id}/sources          -> ranked source list (Cocoscrapers)
  POST /api/sources/resolve {hash}       -> {stream_url | file_urls} (Torbox)
  POST /api/downloads                    start offline download
  GET  /api/downloads
  DELETE /api/downloads/{id}
  POST /api/play {url | file_path}       -> launch mpv
  GET  /api/watch/{id}
  PUT  /api/watch/{id} {position_ms, duration_ms, completed}
  POST /api/trakt/login            start device-code flow -> {user_code, verification_url}
  GET  /api/trakt/status           auth state (pending/connected) + sync status
  POST /api/trakt/sync
  GET  /api/config
  PUT  /api/config

## 10. Frontend screens

- Home: hero (featured), Continue Watching row, Trending row, Your Movies/TV
  rows. Poster cards; resume chips on continue-watching.
- Search: typeahead, results grid (movie/tv tabs).
- Title detail: backdrop, poster, metadata, genres, reviews (TMDB); for TV,
  season/episode list; Play + Download buttons; source list (quality/size/
  seeders) shown when playing.
- Downloads: list with progress bars, cancel/remove, open-folder.
- Settings: TMDB key, Torbox key, Trakt login, download directory, quality
  prefs, cache size. (As built: Playback (mode), Trakt, Sync (Drive), TMDB,
  Torbox, Cache, Updates panels.)
- Now Playing: title, progress bar and Stop. mpv itself handles pause and
  seek. Closing mpv returns here, saves and goes back.
- Context menu (v0.2.5): right-click, the Menu key / Shift+F10, or holding
  Enter 1.4 s on a card (Kodi-style; a short press activates on release).
  Poster cards act on the whole title (movie: Play, Open details, Mark/Unmark
  watched; show: Open details, Mark/Unmark show watched; Continue Watching
  adds Play S/E and Remove from Continue Watching). Episode cards: Play,
  Mark/Unmark episode, Mark watched up to here, Mark/Unmark season. The
  detail page's mark buttons and every menu item say Mark or Unmark for the
  current selection.
- The Trakt dot in the top bar can be dismissed ("Don't use Trakt");
  Settings -> Trakt brings it back. (v0.4.3: the dot is gone; Trakt is
  import-only, S20.)

Styling: dark Netflix-like theme, Tailwind, poster rows with hover scale,
keyboard + mouse nav. (As built: hand-written CSS, no Tailwind; plus a
Library screen for offline content and a 10-foot keyboard focus layer.)

## 11. Config & secrets

- Local config: %APPDATA%/home-media/config.json (gitignored). Dev: a
  .env in backend/ (gitignored).
- Stored locally: TMDB api key, Torbox api key, Trakt client id + access/
  refresh token, download dir, quality prefs. (No client_secret - Trakt
  deprecated it for user sign-in; the app uses the Device Code Flow.)
- NEVER committed, NEVER printed in logs. .gitignore covers config/, data/,
  .env, venv, build output.
- Backend binds to 127.0.0.1 only; no public exposure.

## 12. Security

- Secrets local-only, gitignored, not logged.
- Backend loopback-only.
- Browser-origin allowlist: loopback alone doesn't stop a web page in a
  local browser from calling 127.0.0.1. CORS allows only the Tauri webview
  (tauri://localhost, http(s)://tauri.localhost) and local dev origins, and
  a middleware returns 403 for any request carrying a foreign Origin (CORS
  by itself would still let 'simple' POSTs execute).
- mpv child process; IPC over a local socket (not network).
- As built (v0.2.2): the packaged backend and shell log to
  %LOCALAPPDATA%\HomeMedia\logs (no secrets; access lines off), so failed
  starts on other PCs are diagnosable. mpv ships in the installer (pinned,
  sha256-checked build) next to the backend exe.
- Vendor Cocoscrapers read-only; no exec of untrusted input.

## 13. Build plan (each phase = one worktree + one fresh `opencode run`)

P0 Scaffold
  - git init, AGENTS.md, STATE.md, README.md, .gitignore.
  - Tauri shell (empty window) + FastAPI stub (health endpoint) + SQLite
    schema (S7) + mpv IPC helper stub.
  - Acceptance: `tauri dev` shows a window; backend /health returns 200; DB
    file created with schema.

P1 Cocoscrapers standalone (the spike - highest risk, do first after P0)
  - kodi_stub.py (fake xbmc/xbmcgui/xbmcaddon/xbmcvfs) + coco_driver.py.
  - Vendored Cocoscrapers (untouched) + pip cfscrape, pyaes.
  - Acceptance: driver returns ranked {hash, magnet, quality, size, seeders}
    for a real movie and a real episode, no Kodi.

P2 Torbox resolve + download manager
  - torbox.py (checkcached/createtorrent/requestdl/stream) + debrid_state
    cache.
  - downloads.py (queue, progress, resume via HTTP Range) writing to disk.
  - Acceptance: given a hash, resolve returns a usable stream/file URL; a
    download writes a complete .mkv to disk with progress + resume.

P3 mpv playback
  - mpv.py JSON IPC: play URL/local path, controls, read time-pos/duration,
    respawn on crash.
  - Acceptance: playing an online URL and a local file both work; progress
    read back updates watch_progress.

P4 Trakt tracking + sync
  - trakt.py (device-code login, single-use refresh-token rotation,
    mark-watched, watched/progress/watchlist) +
    sync.py (push/pull, merge, 429 backoff) + watch.py local source of truth.
  - Acceptance: marking watched locally persists offline; with auth, it
    syncs to Trakt and the other machine sees it; survives auth loss.

P5 Frontend UI
  - Screens (S10), Tailwind theme, backend API client, state.
  - Acceptance: browse -> search -> detail -> play -> download -> tracked,
    all through the UI.

P6 Packaging
  - PyInstaller backend .exe; bundle as Tauri sidecar; single Windows
    installer; config on first run; optional auto-update.
  - Acceptance: clean install on a fresh Windows machine; play + download +
    sync all work.

## 14. Risks & mitigations

- Cocoscrapers shim fragility -> fake the 4 Kodi modules, keep the library
  untouched; spike in P1 before building on it.
- Torbox createtorrent 60/hr uncached cap -> checkcached first, cache
  debrid_state, avoid redundant adds.
- TMDB/Trakt rate limits -> aggressive caching, de-dupe, backoff + jitter on
  429, proportionate traffic.
- mpv crashes -> respawn + socket health-check.
- Tauri + Python lifecycle on Windows -> backend as a managed sidecar .exe,
  spawned/killed with the shell.
- Secrets leak -> gitignored, loopback-only, never logged.

## 15. Open decisions (need user input before P0)

- Confirm repo is C:\ai\repos\home-media (already chosen).
- Confirm P0 -> P1 order (scaffold then spike) vs spike-first.
- Trakt app: user must register a free app (verified GitHub) to get
  client_id/secret.
- Torbox API key + plan tier (for P2 testing).
- TMDB API key (free, from themoviedb.org settings).
- Default download directory (e.g., a media folder on each machine).

## 16. Migration: Trakt -> Cloud-Storage Sync (appended)

Status: COMPLETE (2026-11-13). P-M0 decisions locked; P-M1..P-M6 executed
(this session); P-M7 runbook below. Supersedes the Trakt-sync portions of S7
(watch tracking model), S8.2 (Trakt endpoints), and P4 (Trakt tracking +
sync). The local DB stays the live source of truth; Trakt is reduced to a
one-time import; the shared record moves from Trakt to a per-title cloud
file behind a storage adapter.

Why: the Trakt dev app holds only `public offline_access` (no `scrobble:post`),
so push-to-Trakt is blocked with no self-serve or proven grant path, and
production access requires premium (rejected). A cloud file is offline-first,
portable, machine-agnostic (OAuth, no per-machine daemon), and swappable
(Drive -> B2 -> local folder).

Model:
- Local DB = live, offline-first, per-machine peer (NOT a disposable cache).
  It doubles as the offline outbox - no separate outbox file.
- Cloud = one file per title (metadata + watch state), the shared durable
  record. A fresh machine pulling the folder gets library + watch state.
- Sync = bidirectional last-write-wins merge by `updated_at`.
- Storage adapter (`backend/app/storage.py`): `LocalFolder` + `Drive`
  (OAuth, personal) backends behind one interface. Transport is swappable.

Phases (each stops cleanly; one commit per phase; no push to origin):

P-M0 Decisions (no code)
  - Confirm: Google Drive via OAuth (personal); folder = My Drive/HomeMedia/.
  - Confirm: stable per-machine device id (configured, not hostname).
  - Confirm: versioned per-title file format (metadata + watch state).
  - One-time manual: Google Cloud project + OAuth desktop client + enable
    Drive API. The app consumes the credentials.

P-M1 Schema retrofit (additive, safe)
  - Add `device` to watch_progress and titles (updated_at already in S7).
  - Backfill existing rows: updated_at = baseline now, device = machine id.
  - db.py: idempotent ALTER TABLE ADD COLUMN with defaults. No data loss.

P-M2 Storage adapter (new backend/app/storage.py)
  - Interface: list_titles(), read_title(key), write_title(key, data),
    delete_title(key) (optional).
  - LocalFolderBackend: per-title JSON in movies/, shows/.
  - DriveBackend: OAuth (personal) + Drive API, same folder layout.
  - Shared versioned per-title JSON schema. Config: backend + connection.
  - Tests: write->read round-trip (LocalFolder temp dir; Drive mocked).

P-M3 Sync engine (rewrite backend/app/sync.py)
  - pull(): cloud -> merge into DB (LWW by updated_at).
  - push(title_key): DB state -> cloud file.
  - merge(): LWW per title/episode (later updated_at wins).
    As built (2026-12-05): a doc for a title this machine doesn't have
    creates the title only when the doc has watch progress valid for its
    type (or, since v0.5.1, a hide or a season layout), copied verbatim so
    nothing is re-pushed. Browse-only docs are
    skipped. Until then, unknown titles were always skipped, so a fresh
    install's Continue Watching stayed empty.
  - Sync button = pull() + push pending. Debounce progress pushes.
  - Deprecate (not delete) the Trakt /scrobble/stop push path.
  - Tests: LWW cases, pull->DB, push->cloud (mock).

P-M4 Hooks + config (small)
  - Startup: pull() + merge (offline-safe).
  - State change: update DB (updated_at, device) + push(title_key) debounced.
  - Settings: backend selection, device id, Drive "Connect" (OAuth flow ->
    store refresh token), sync status.
  - Offline: changes land in DB, push on next successful sync.

P-M5 One-time Trakt import (preserve the past)
  - "Import from Trakt": get_history() -> map to titles + watch_progress by
    TMDB id -> write into DB (and thus the cloud). Reuses trakt.py.
  - After this, Trakt is optional (no ongoing sync).

P-M6 Cutover + verification
  - DB intact post-schema (titles + watch_progress rows unchanged).
  - Round-trip across two simulated machines (two LocalFolderBackends).
  - Offline: cloud down -> local works; changes persist; sync when back.
  - Import: Trakt history lands in DB. Conflict: LWW correct.
  - Add test_storage.py + test_sync.py; update test_trakt.py (import-only).

P-M7 Rollback / safety (runbook)
  Safety properties (why each layer is safe to roll back):
  - Schema additive: `device` was added via idempotent `ALTER TABLE ADD
    COLUMN` in init_db (P-M1); the P-M4 device backfill is also idempotent.
    Old builds ignore the new columns; no data can be lost by the schema.
  - Cloud additive: every storage operation is wrapped per-title and
    per-sync; a failed/absent backend (factory returns None) only skips the
    sync iteration. Cloud failures never write to the local DB. Deleting the
    cloud folder loses nothing locally — the local DB is the source of truth.
  - Trakt kept: the client (device-flow auth) and the one-time import
    (P-M5) remain; the removed ongoing-sync code is recoverable verbatim
    from git history (the parent of f752580).

  As built (v0.2.2): a Google-refused refresh token (revoked, or the 7-day
    expiry of an OAuth app left in "Testing") no longer raises: sync pauses,
    `drive_auth_error` is stored, and the UI shows a top-bar Google Drive dot
    plus Reconnect Drive / Disconnect in Settings -> Sync. Network errors during
    refresh are transient and only logged. Startup and the sync loop guard
    every cloud error. The browser callback ends a pending sign-in on success,
    cancel or error (`/drive/status` -> pending / connect_error).

  Rollback levels:
  - L1 — stop Drive sync (keep local-folder snapshot sync):
      `PUT /settings {"storage_backend": "local"}`.
      make_cloud_backend() then builds a LocalFolderBackend rooted at
      `storage` next to the database (machine-local, never shared; or
      `storage_local_root`), so the 5-minute loop
      keeps writing a local snapshot and nothing reaches Google Drive.
      No code change; effective on the next sync tick (~5 min).
      Without that setting a PC that isn't connected to Drive syncs nowhere
      (v0.5.1); its changes stay pending until it is.
  - L2 — stop Drive permanently: L1 + delete the Drive credentials from
      settings (drive_client_id/secret, drive_access_token/refresh_token,
      drive_root_folder_id). The /drive/* routes then report disconnected.
  - L3 — restore ongoing Trakt sync (only if Trakt's scrobble scope opens):
      `git revert f752580` restores the deprecated Trakt push/pull/loop and
      drops the one-time import; re-run the suite and re-merge.

  Phase commits (main, unpushed as of P-M7):
  - P-M1 08b4dda (device column + backfill)
  - P-M2 b3fc6c6 (storage adapter core), 5a3fe05 (DriveBackend)
  - P-M3 3e525a6 (sync engine), b663b87 (pusher + 5-min loop)
  - P-M4 0afa7cc (OAuth + settings), 3c45574 (wiring + device stamping)
  - P-M5 f752580 (one-time Trakt import; ongoing Trakt sync dropped)
  - P-M6 14ec160 (cutover verification tests)
  - P-M7 this section (doc-only)
  193 tests pass on main.

What does NOT change:
- Local DB tables (titles, watch_progress) - additive columns only.
- TMDB-id keying; watch.py dumb store; trakt.py client (kept for import).

Risks / open items:
- Google OAuth setup (project + client) is the one non-code manual step.
- LWW merge is the one design surface that most needs to be right.
- Refresh token copied to new machines (config) - same as existing auths.
- Drive rate limits non-binding at watch-state frequency; debounce keeps it low.

------------------------------------------------------------------------

## 17. v0.3.0: "press Play and it just works" (planned 2026-12-07, released 2026-12-08)

Agreed with the user on 2026-12-07; built in three rounds and released on
2026-12-08 (as-built notes in S17.9). The
per-item design (current behaviour with file:line refs at 411fafc, the
change, edge cases, tests, how the user checks it) is in
docs/plan-v0.3.0.md; this section is the summary and the decisions.

Goal: fewer clicks and waits from "I want to watch this" to playing, and a
sturdier app underneath, without giving up the core promise: lightweight and
responsive on low-end hardware (the HTPC). Every item is judged against that.

### 17.1 Items

| # | Item | Area | Size |
|---|------|------|------|
| 1 | One-click Play + Play button settings | Playback flow | M |
| 2 | Cache scraped sources 30 min, strictly per title | Playback flow | M |
| 3 | Leave Now Playing when an episode ends by itself | Playback flow | S |
| 4 | Audio/subtitle languages; original audio for non-English titles | Playback flow | M |
| 5 | Air dates on episode cards ("Airs ..." when unaired) | Playback flow | S |
| 6 | Progress tracking in the backend + mpv command lock | Reliability | M |
| 7 | Downloads get a season | Reliability | M |
| 8 | Clean shutdown on every path + stuck-download reset | Reliability | M |
| 9 | Torbox "not cached" expires (~6 h) | Reliability | S |
| 10 | Faster Home load (parallel TMDB lookups, cap 4, measured) | Performance | S |
| 11 | HDR check on the HTPC (HDR10 + Dolby Vision profile 5) | Testing | S |
| 12 | Settings screen in categories | Settings | M |
| 13 | Feedback while a source starts playing | Playback flow | S |
| 14 | Keyboard focus in the source list (bug) | Playback flow | S |
| 15 | Unique download file names (corruption bug) | Reliability | S |
| 16 | Failed downloads say why | Reliability | S |
| 17 | Drive push off the event loop | Reliability | S |
| 18 | One sync at a time | Reliability | S |
| 19 | 12 h TMDB cache for shows still airing | Playback flow | S |
| 20 | Lighter download progress writes | Performance | S |
| 21 | Browser tests run in build-test.bat | Testing | S-M |
| 22 | Sync "Remove from Continue Watching" | Reliability | M |
| 23 | Lightweight check: resource baseline v0.2.6 vs v0.3.0 | Release gate | S |
| 24 | Update bubble at startup (fix, amber, version, 12 h re-check) | Settings | S |

### 17.2 Decisions (user, 2026-12-07)
- Play button (Settings -> Playback): "Play the top source" (default) or
  "Always show the source list". Under the first, "If it fails": "Open the
  source list" (default) or "Try the next source automatically" (up to 3,
  then the list). "Choose source..." stays in the card/episode menu.
- Source cache: 30 minutes. A cached list is only ever served for the exact
  (tmdb_id, type, season, episode) it was scraped for; the response echoes
  its key and the picker checks it.
- Languages: English audio and no subtitles for English titles. Any title
  whose TMDB original_language isn't English plays in its original language
  (setting, on by default); subtitles turn on only when the audio isn't
  English. No external subtitle download.
- Episode cards show the air date ("May 8, 2025"); unaired ones "Airs Jun 3,
  2026".
- Progress tracking moves to the backend; the watched threshold stays 90%
  (modern film credits are ~5% of runtime, TV credits shorter).
- Settings: five categories (Playback, Language, Accounts, Storage, About),
  a rail + pane, only the open category loads. Settings stay per PC (no Drive
  sync of settings in 0.3.0).
- Home load: concurrency capped at 4 for low-end hardware, kept only if
  measured faster.
- HDR: both dev-PC monitors and the HTPC TV are HDR10; none is Dolby Vision
  (a PC can't trigger DV mode anyway). mpv's gpu-next converts DV profiles
  5/8, so the check is colours, not a DV badge.

- Update bubble (item 24, added 2026-12-07): the startup check exists but
  never shows anything; fix it, show it amber with the version, and re-check
  every 12 hours.
- Baseline (item 23, first half): taken on the HTPC on v0.2.6, recorded in
  docs/perf-baseline.md.

### 17.3 Out of scope for 0.3.0
Autoplay of the next episode (the user will design it separately),
watchlist, refresh-rate switching, external subtitle download, syncing
settings between PCs.

### 17.4 Rounds (each ships as one release branch, tested with
scripts\build-test.bat)
- Before round 1: 23, the v0.2.6 baseline on the HTPC.
- Round 1, foundations: 6 + 17, 3, 8 + 18, 7 + 15 + 20 + 16.
- Round 2, settings + playback flow: 21 first, then 12 + 24, 14, 2, 9, 13,
  1, 4, 5 + 19. Items 14, 13 and 1 all change the source list, in that order.
- Round 3: 10, 22, 11, then 23 again on the release candidate (going over
  +15% memory or +2 points CPU triggers an investigation before release).
- Then the release: bump to 0.3.0 (AGENTS.md, "Releasing and wrapping up").

### 17.5 Answers to the design questions (user, 2026-12-07)
The X asks first when a download is running; download folders per title
(`Title (Year)/`, `Show/Season 01/Show S01E02.mkv`); a "Sources" button next
to Play; the context-menu browser test moves to fakes; Playwright on the dev
PC is fine; forced subtitles show automatically; the short language list;
resource thresholds prompt an investigation rather than block. Details at
the end of docs/plan-v0.3.0.md. One change from
the first sketch: mpv only delivers events while the app waits for a
command's reply (mpv.py MpvClient.command), so the backend watcher (item 6)
polls mpv every 2 s in-process instead of subscribing to property changes.
That is the same cadence the Now Playing screen polls at today, but without
an HTTP round trip, and the screen then reads the watcher's cached state.

### 17.9 As built (v0.3.0, released 2026-12-08)

All 24 items shipped: round 1 PR #19, round 2 PR #20, round 3 PR #21,
release PR #22. Differences from the plan and the new surface:

- **Data model:**
  - `downloads.season`, `downloads.error` (migration with a DB backup).
  - `debrid_state.checked_at` (not-cached entries expire after 6 h).
  - Settings keys:
    - `play_button` (top|list), `play_fallback` (list|next);
    - `audio_lang`, `sub_lang` (a short list), `prefer_original_audio`;
    - `hdr_auto_switch`, plus the internal `hdr_switched_display` marker.
  - The sync title doc gains an optional `hidden_at`; `DOC_VERSION` stays 1.
- **API:**
  - `POST /play` takes `title_id`, `type`, `season`, `episode`, which start
    backend progress tracking and choose the languages.
  - `/play/position` reports the watcher's state (`ended`, `error`).
  - `POST /shutdown` (the shell's graceful stop).
  - `POST /sync?reason=quit|close` pushes only what changed on this PC
    (`leave_sync`); manual and loop syncs stay full and one at a time.
  - `GET /sources/...` takes `refresh` and echoes `key`, `from_cache`,
    `age_s`.
  - `GET /config` adds `log_dir` and `download_bytes`, and `?sizes=false`.
  - `DELETE /library/{id}/seasons/{s}/episodes/{e}`.
  - `GET /settings` returns the new keys and `languages`.
- **Backend modules:**
  - `playback.py` (PlaybackWatcher);
  - `source_cache.py` (30 min, 64 entries, keyed by tmdb_id, type, season,
    episode);
  - `hdr.py` (HdrSwitcher, WindowsDisplayApi);
  - `routers/library.py` `continue_watching()` (4 lookups at a time, no
    IMDb).
- **Playback:**
  - mpv commands share one RLock.
  - Languages are set over IPC (`set_track_prefs`), not as launch options.
  - The HDR switch is made once the first frame plays.
- **Shell (lib.rs):**
  - The window's X hands over to the frontend's `exitAndSync`, with
    `cancel_close` when the user says no.
  - `stop_backend` asks `/shutdown` first and kills after 5 s (since 0.5.1
    `backend::stop`).
  - Since 0.5.1 the shell watches the backend for as long as the window is
    open and starts it again when it dies (`backend.rs`: at most twice in 10
    minutes, not when it was asked to stop). The page waits for it, or shows
    "The backend stopped." with Retry (`start_backend`).
  - The backend and mpv end with the app's process, also when that is killed
    (`job.rs`, a Windows job object). A film's HDR is put back at the next
    start then, as after a crash.
- **Frontend screens:**
  - Settings is a rail of five categories (Playback: Play button,
    Fullscreen mode, HDR; Language; Accounts: Torbox, TMDB, Google Drive,
    Trakt; Storage: Downloads, Cache; About: Updates, Logs). Up/Down move
    within a card, Left/Right between cards.
  - The detail page has Play and Sources.
  - Card menus gain "Choose source…" and "Download".
  - The source list takes focus, has Refresh, and shows steps and errors
    per row; one-click Play shows a status box.
  - Episode cards show air dates.
  - The update dot is amber and names the version.
- **Tests and tools:**
  - `desktop/tests/run_all.py` (10 faked browser tests) runs in
    build-test.bat.
  - `scripts/measure_home.py` and `scripts/hdr_check.py`.
  - Release gate results are in `docs/perf-baseline.md`.
- **Not done / later:** switching HDR before the first frame; download
  speed in measure.ps1. Item 11 grew from a check into the HDR switching
  feature after the user's test.


## 18. v0.3.1 and v0.4.0 (released 2026-12-08 and 2026-12-09)

v0.3.1 (PRs #25-#26), as built:
- **Faster launch:** the Drive sign-in and startup pull run in the
  background after the backend answers (`GET /sync/startup` reports
  done / changed; Continue Watching refreshes once if rows changed). The
  frontend checks `/health` every 150 ms; `POST /startup-timing` logs a
  "startup:" line. Since 0.5.1 the shell checks the port by taking it
  (`port.rs`), the backend takes the port before it loads the app, so the
  page's one `/health` request waits in line (20 s at most), and all HTTP
  clients share one TLS context (`app/tls.py`).
- **Watch status on every card:** `POST /watch/status {titles: [{id,
  type}]}` -> per title `{frac, done}` (movie position; show watched /
  aired regular episodes, plus `watched`, `aired`). `decorateCards` in
  watched.js draws a bar and a check after a row is drawn.
- Providers load once per process; `HM_TRACEMALLOC=1` opt-in memory
  tracing; measure.ps1 records `dl_mb_s`.

v0.4.0 (PRs #29-#33; design and record: docs/plan-v0.4.0.md), as built:
- **Data model:**
  - `season_layout(title_id, type, choice, chosen_at)`: "auto", "tmdb" or
    "group:<TMDB episode group id>". Synced in the title doc as an
    optional `season_layout` (newest wins); `DOC_VERSION` stays 1.
  - `downloads.display_season`, `downloads.display_episode`: an anime
    episode's numbers as shown, for file names and labels only. Every
    other column keeps TMDB's numbering.
- **Backend modules:**
  - `seasons.py`: picks a layout from TMDB's "Seasons" episode groups
    (`is_anime`, `season_layout`, `to_display` / `to_tmdb`,
    `episode_numbers` = tmdb / display / absolute).
  - `anime_sources.py`: nyaa RSS (two OR queries per episode, `episode_matches`
    on every result name, tags), merged with Cocoscrapers in
    `routers/sources._scrape_anime`. `coco_driver.rank_sources` ranks
    quality, then subtitles / audio by the Language settings, HDR, seeders,
    size. Scrapes stop after 5 s (`SCRAPE_BUDGET_S`).
  - `torbox.check_cached_many` (one request per 100 hashes);
    `torbox.pick_file` matches anime packs by every numbering and returns
    None when a pack lacks the episode.
  - `season_downloads.py` (`SeasonJobs`): a job per POST /downloads/season.
  - `display.app_monitor()`: the monitor the app window is on (HDR).
  - `mpv.choose_full_subtitles`: full subtitles over "Signs & Songs" when
    the audio isn't in the subtitle language.
  - `watch.upsert_progress(restart=True)`: rewatching something watched
    puts it back in progress after 2 minutes (`REWATCH_RESET_MS`).
  - `sync._pull`: one future per doc read; an unread title isn't pushed,
    and nothing is when the listing fails.
- **API:**
  - `GET /tmdb/title/{id}` adds `layout`, `layout_choice`,
    `layout_choices` for anime; `PUT /tmdb/layout/{id} {choice}`.
  - `POST /sources/resolve` takes `title_id` and `type` (anime pack
    numbering).
  - `POST /downloads` takes `display_season` / `display_episode`.
  - `POST /downloads/season {title_id, title, label, episodes: [{season,
    episode, display_season?, display_episode?}]}` starts a job;
    `GET /downloads` lists jobs under `seasons`;
    `DELETE /downloads/season/{id}` stops a running job or dismisses a
    finished one.
- **Frontend:**
  - The detail page lives in `desktop/src/detail.js` (a classic script
    loaded before the others). `seasonView(d)` hides layouts from the page:
    the season list shows real seasons (with a subtitle when the name says
    more), and every label shows real numbers.
  - The picker row: Season, Play (names the selected episode), Sources,
    and two groups that open beside them, Download (this episode, the
    season) and Watched (the season, the show). Marking one episode is in
    its card's menu. A card is selected after the mouse rests 250 ms.
  - A heading over the episodes with the season's own name, aired count
    and year, when the name says more than "Season N".
  - Library cards show watch status; the library title page shows a bar
    per episode. The Downloads page shows season jobs (Stop / Dismiss).
- **Tooling:** build-test.bat skips the backend tests, PyInstaller and
  staging when backend/ is the tree already staged, and the browser tests
  when desktop/src and desktop/tests last passed (tree hashes in %TEMP%;
  `FORCE=1` runs all). run_all.py runs 4 tests at a time and reruns a
  failed one alone. Scripts: `anime_survey.py`, `anime_source_probe.py`,
  `scrape_timing.py`.
- **Next:** 0.5.0 play next / skip intro (see docs/plan-v0.4.0.md,
  "Decided for later releases"). The refactor and CI planned for 0.6.0 were
  done in 0.4.5; 0.6.0 is UI/UX improvements.

## 19. v0.4.1 and v0.4.2 (released 2026-12-09 and 2026-12-10)

v0.4.1 (PRs #35-#36; review 2026-12-09 §1, §2, §3, §5), as built:
- **Season downloads:** `SeasonJobs` records each episode's download id;
  the retry pass skips an episode whose download was cancelled or removed
  by hand (`DownloadManager.row_state(dl_id)`: no row, or failed with
  "Cancelled" / "Removed").
- **Downloads pause during a lookup:** `DownloadManager.paused_for_lookup()`
  (a context manager; nested lookups count) clears an `asyncio.Event` the
  chunk loop waits on, for at most `LOOKUP_PAUSE_MAX_S` (15 s) in total.
  `routers/sources.py` wraps both scrapes (anime and the rest) in it.
- `seasonSubtitle(s, showName)` (detail.js) drops a name equal to the
  show's. `coco_driver` ignores SyntaxWarnings from cocoscrapers modules.

v0.4.2 (PRs #37-#39; design and record: docs/plan-v0.4.2.md), as built:
- **Anime tab:**
  - `TmdbClient.anime()` / `GET /tmdb/anime` ->
    `{airing, popular: {movie, tv}, new: {movie, tv}, top: {movie, tv}}`:
    seven TMDB discover calls with `with_genres=16` and
    `with_original_language=ja`. Airing (an episode 7 days back to 7 days
    ahead) is cached `TTL_ANIME_AIRING` (6 h); Top Rated needs
    `ANIME_TOP_MIN_VOTES` (300) votes.
  - Continue Watching items (`routers/library.py`) and library titles
    (`library._cached_is_anime`, from `tmdb_cache` whatever its age) carry
    `anime` (`seasons.is_anime`).
  - Frontend (home.js): `CAT_TABS`, `ANIME_SUBS`, `filterByCat(items, cat,
    sub)`, `tmdbIsAnime`, `catTabsEl`; tabs remembered in localStorage
    `hm.tabs.home|search|library`; `loadAnimeRows` / `animeHomeRows`.
    Browser test: `smoke_anime_tab.py` (real titles).
- **Google Drive:**
  - `drive_auth.DRIVE_SCOPE` is `https://www.googleapis.com/auth/drive.file`
    (non-sensitive): the app sees only files its OAuth client created.
  - `_bootstrap_root` reuses `drive_root_folder_id` when the sign-in can
    see it; otherwise it creates a HomeMedia folder and logs a warning with
    the old and new ids.
  - `storage.DRIVE_TIMEOUT` = 15 s read, 10 s connect;
    `DriveBackend._get` retries a timed-out GET once (`DRIVE_GET_TRIES`).
    Writes aren't retried.
  - The OAuth app is published. Its home page, privacy policy and terms
    are on GitHub Pages (`gh-pages`, https://marcpelve.github.io/home-media/),
    the Branding page's authorized domain is `marcpelve.github.io`, and
    Data Access lists only `drive.file`.
- **Next:** 0.5.0 play next / skip intro; 0.6.0 UI/UX improvements (S18).

## 20. v0.4.3 (planned 2026-12-10; docs/plan-v0.4.3.md)

As built (released 2026-12-19, tag v0.4.3 on 9c3e8f2; PRs #41-#43):
- **Recommendations from TMDB** (`app/recommendations.py`,
  `GET /tmdb/recommendations` -> `{for_you: {cat: [...]}, because: {cat:
  {seed: {id, type, title}, items: [...]}}}`, both empty when nothing's been
  watched; `for_you` was one list for all tabs before v0.4.4):
  - Seeds: per tab, the last `FOR_YOU_SEEDS` (10) titles watched that show
    under it, one per (id, type), by `completed_at`, else `updated_at` (rows with no progress and
    not completed don't count).
  - `TmdbClient.recommendations(id, type)`: TMDB
    `/{type}/{id}/recommendations`, cached `TTL_RECOMMENDATIONS` (1 day),
    items with `media_type`.
  - For You: merged, ranked by how many seeds recommend a title, then
    average position, then popularity (`FOR_YOU_MAX` 20), kept to the tab.
    No row for a tab with only one seed. Up to `LOOKUPS_AT_ONCE` (8) TMDB
    requests at once, `MAX_DETAIL_LOOKUPS` (40) detail lookups per request.
  - Because You Watched, one per tab (`CATS`: all, movie, tv, anime,
    anime:tv, anime:movie): the seed is the newest title that shows under
    that tab (`cats_of`; anime from the cached TMDB details, a title with
    none looked up once). Its picks are kept to the tab (`in_cat`,
    `rec_is_anime` on TMDB's genre_ids / language), minus that tab's For
    You picks, unless fewer than `BECAUSE_MIN_ITEMS` (4) would remain. The
    frontend draws only the open tab's (`recsTabKey`, `opts.recsTab`).
    Round 1 testing: one row from the very last title left Movies and TV
    empty after an anime. For You is still one list (review 2026-12-19 §1).
  - Both skip titles with any watch_progress row or in continue_hidden. One
    seed's failed lookup drops only its picks.
  - Frontend: the two rows are appended last on Home and on the Anime tab
    (`opts.recs`), filtered by `filterByCat`; anime comes from `normTmdb`.
- **Trakt is import-only:** `GET /trakt/recommendations`,
  `TraktClient.get_recommendations`, the top-bar dot, its dismiss button and
  the `trakt_dot_dismissed` setting are gone. Sign-in and Import stay.
- **Anime tab:** `TmdbClient.anime()` lets each discover call fail on its
  own (that row comes back empty, logged).
- **Quit budget:** `DriveBackend(timeout=, get_tries=)`;
  `create_backend` / `make_cloud_backend` take `timeout` (no retry).
  `ProgressPusher.flush(budget_s, timeout_s)`. Leaving the app:
  `LEAVE_SYNC_BUDGET_S` 13 s in all, `QUIT_HTTP_TIMEOUT_S` 3 s per request;
  the lifespan flush: `SHUTDOWN_FLUSH_BUDGET_S` 4 s, 1.5 s per request.
  `write_title(deadline=)` raises `WriteSkipped` before writing when less
  than two request timeouts are left; skipped titles stay unsynced.
- **Only changed docs are read:** `DriveBackend.list_versions()` ->
  `{key: "fileId@modifiedTime"}`; table `remote_seen(scope, key, version,
  data_ts)` with `scope = "drive:<root folder id>"` (rows of other scopes
  are dropped). `_pull` skips a doc whose version was already merged; its
  stored row times stand in for the push check (next point). A version is recorded only
  after a merge without error, or after our own push (`sync._write_doc`,
  v0.4.4: `write_title` returns the new version from the upload's answer),
  so a push isn't downloaded again. Sync log lines add ", N read, M unchanged".
- **What to push is decided row by row** (v0.5.1, `sync._row_times`,
  `_has_newer`): a title is pushed when an episode, the hide, the season
  layout or the title data here is newer than on Drive, or missing there.
  Until v0.5.0 it was one newest time per title, so an episode watched
  offline never got to Drive once the other PC had pushed a later one.
  `remote_seen.row_times` holds the time of every row in the doc; rows
  recorded before v0.5.1 have none, so the first full sync after the update
  reads every doc once. Equal times are never pushed.
- **Pushes don't lose the other PC's changes** (v0.4.4, `sync._write_doc`):
  when Drive's version of the title isn't the one this PC last merged, the
  push merges it first and builds the doc again. `write_title(replaces=)`
  deletes only the files whose content is in the new doc: the listed ones
  that were merged, and the last one this PC wrote (Drive's listing can lag).
- **More than one doc for a title** (found on the user's Drive 2026-12-23):
  `_list_subfolder` keeps every copy, a version covers all of them,
  `read_copies` reads them all, and the full sync merges them and writes one
  doc back (`duplicates()`, logged).
- **A push creates the new doc first, then deletes the old one** (v0.5.1; it
  was the other way round, so a full Drive left the title without a doc). A
  delete that fails leaves two docs, and the next sync merges them.
- **Docs this version can't merge** (v0.5.1, `storage.doc_problem`): a doc
  with a higher `version` than `DOC_VERSION`, or a value of the wrong kind,
  skips that title only. It's never written over, is reported once per launch
  (`sync._unreadable`) and stays in the sync status. Missing and unknown
  fields are fine. A file that isn't JSON is still replaced.
- **Host check:** `main.reject_foreign_hosts` answers only Host
  127.0.0.1, localhost or [::1] (400 otherwise, logged); `ALLOWED_HOSTS`.
- **Library:** `library._cached_details` reads `movie/{id}` / `tv/{id}`
  for both the offline lookup and the anime flag.
- **Pending count** (#41): `pending_push_count(db_path, pusher)` counts
  titles: the pusher's queue (`pending`) and failures (`unsynced`), plus
  titles with a watch row from this device (`watch._device_id`) newer than
  the last full sync that the pusher hasn't pushed since
  (`ProgressPusher.pushed_at`, stamped when a push starts). Timestamps are
  compared normalized (pulled rows keep the doc form). Sync now re-renders
  the panel; times shown in local time.
- **Low spec HDR** (`app/hdr_lowspec.py`, setting `hdr_sdr_mode`:
  `quality` default / `low_spec`, Settings > Playback > HDR > "On an SDR
  screen"):
  - /play loads the file paused when HDR switching could apply **or** low
    spec is on. After `HdrSwitcher.video_loaded`, `maybe_apply` checks:
    PQ/HLG video, not switched, `HdrSwitcher.output_hdr` not True (Windows
    HDR off or unknown), Dolby Vision profile (`current-tracks/video/
    dolby-vision-profile`) not 5 or 10. Then `set vo gpu` and
    `apply-profile fast`; the playback mode's own timing stays.
  - If /play got no video params in time, the watcher's `_check_hdr`
    applies it mid-film.
  - `MpvClient.mark_needs_fresh_start`: the next `ensure_running` restarts
    mpv, so the next file gets the launch options again.
  - `FallbackWatch` (watcher poll, 2 s): `frame-drop-count` +
    `vo-delayed-frame-count`; falls back to `video-sync=audio` once late
    frames show in `BAD_POLLS` (5) of the last `WINDOW_POLLS` (8) polls
    and total `MIN_LATE` (15)+. The first `GRACE_S` (15 s), pauses, and
    `SETTLE_S` (5 s) after an unpause or a seek don't count.
  - Dolby Vision-only releases (`coco_driver.is_dv_only`, by name) rank
    last, below 1080p, when low spec is on and `HdrSwitcher.stays_sdr` for
    the app's monitor (`dv_only_last`, v0.4.4). Applied per /sources
    response, so the scrape cache doesn't depend on it; the frontend drops
    its kept lists when a setting is saved.
  - Measurements: docs/playback-smoothness.md, "HDR on an SDR screen".

## 21. v0.4.5 (released 2026-12-23)

Tag v0.4.5 on e94e02c; PRs #48-#52. v0.4.4 (PRs #46-#47) is under S20.
- **Tests on GitHub** (`.github/workflows/tests.yml`): every push except
  `.md`-only ones; the backend on Windows, the browser tests on Linux.
- **main.js split** into one file per area (AGENTS.md, "Layout").
- Build stamp (v0.4.5): `desktop/scripts/build-info.cjs`, run by `npm run
  build` in every build, writes version, release/test, branch, commit and
  time into dist/index.html (`<meta name="hm-build">`) and next to the staged
  home-media.exe (`build.json`). The backend reads it once at start
  (`app/build_info.py`), logs it and returns it from `/health`; About shows
  the app's and warns when the two differ (the app reuses a running backend
  and never stops one it didn't start).
- Code review fixes (v0.4.5, 2026-12-23):
  - `torbox.pick_file`: a pack with several videos and none that can be told
    to be the episode gives no file, for every show (it played the largest).
    It also reads "S01E01E02", "102", "Episode 2", "02 - Title"; the loose
    styles count only when exactly one file has them.
  - `library.upsert_title` stamps updated_at only when something changed, and
    the full sync pushes only titles with watch rows, a hidden_at or a season
    layout. Docs already on Drive for browsed titles are left there.
  - Torbox's cached check: a failed batch costs one request (10 s at most),
    and a "cached" answer is asked again after a week (`CACHED_TTL_H`).
    Play and season downloads try cached sources first (`playOrder`).
  - TMDB unreachable: an expired answer is used instead of failing, and for a
    minute without asking again. `prune_cache` runs at start.
  - Frontend: a screen that waits for data checks `viewGen` before drawing.
- Drive sign-in without typing credentials (v0.4.5, `app/drive_client.py`):
  release.yml passes the DRIVE_CLIENT_ID / DRIVE_CLIENT_SECRET secrets to
  build.cjs, which writes drive-client.json next to home-media.exe. A client
  saved in Settings wins over it; with neither, Settings asks for one. The
  sign-in uses PKCE.

## 22. v0.5.0 (released 2026-12-24)

Tag v0.5.0 on 687d225; PRs #54-#59.

### Play next (2026-12-23)
- **Pieces:** `app/play_next.py` (when, what, and the hand-over),
  `app/mpv_scripts/home_media.lua` (draws the buttons, takes keys and the
  mouse, counts down), the watcher (`playback.py`) calling in on every poll,
  `routers/play.py` `start_playback` (shared by /play and play next).
- **Messages** over mpv's pipe: `hm-offer <json>` and `hm-clear` (the
  countdown, Still watching?), `hm-button <json>` and `hm-button-off` (the
  mouse button) in; `hm-choice <id> next|dismiss key|mouse|countdown` out, as
  a client-message event. The watcher polls every 0.25 s while either is on.
- **The mouse button:** from 88% to the end, only while the mouse moves (gone
  1 s after it stops, 3 s with the pointer on it), also after Cancel and after
  seeking back. It never comes up by itself: that early it could disturb the
  episode. Clicks are taken only on a button, so mpv's seek bar keeps working.
- **The close button** (X, top right): on any mouse movement the whole time,
  also with a countdown up. It quits mpv like `q`, so the watcher saves the
  position as it always did. Its click area reaches into the corner. It fades
  in and out over 0.5 s (`new_fade`), and so do the other buttons. A Back
  button, top left, waits for the mini player (the user, 2026-12-24).
- **The countdown** (`offer_times`): 10 s, at a credits chapter (Credits,
  Outro, Ending, ED) in the last third. Without one, or with a scene of 20 s
  or more after the credits, over the last 12 s. Files differ within a season:
  of 7 Dexter: Resurrection episodes, 4 had the chapter (65-68 s before the
  end) and 3 didn't. backend.log says which, with the file's last chapters.
- **Getting it ready** at 80%, or a minute before the credits: a downloaded
  file, else /sources and /sources/resolve like one-click Play, cached first,
  up to 3 tries. A link older than 2 hours is fetched again.
- **The hand-over:** the episode is saved as watched, the session ends without
  switching HDR back, and the next file loads into the same mpv. If it isn't
  HDR, `HdrSwitcher.video_loaded` switches back before it starts. With Low
  spec on, mpv restarts between two episodes, as between any two files.
- **Still watching?** after 2 in a row started by the countdown; a press or a
  pause starts the count again. No answer: the file ends and nothing plays.
- **API:** `POST /play/next` (Now Playing's button; 409 without a next one);
  /play/position adds `playing_now`, `next` and `source`. /play/progress now
  saves what the watcher is playing, not the caller's episode.
- **The end of a file:** mpv says "eof" for a lost connection too.
  home_media.lua reports where the file really was (`hm-ended`), and with more
  than 30 s left it isn't the end: the place is kept, nothing follows.
- **Setting:** `auto_play_next` ("1" by default).
- **Skip intro** (`app/skip_intro.py`): `intro_times` finds the opening among
  the file's chapters, or nothing. mpv gets the times once (`hm-skip`), and
  home_media.lua shows the button, by itself for 8 s and then on mouse
  movement, and jumps. "Intro" counts only when no chapter names the opening,
  because in some files it's the story before it. `recap_times` does the same
  for "Previously on" (Skip recap); a file can have both.
- **Checked with a real mpv** (Linux, no display): four episodes in a row,
  the question after two, stopping after the last aired one.

### Also
- A release waits for the tests (release.yml calls tests.yml).
- No TMDB key: `TmdbNotConfigured`, without a warning per title.
- mpv is pinned for every build (AGENTS.md, "mpv"): `app/mpv_pin.json`,
  `app/mpv_build.py`. `GET /mpv` says which one is there: `state` is pinned,
  other or missing. `POST /play` answers 503 with what to do when it's
  missing. mpv runs with `--config-dir` set to the app's own folder.

## 23. v0.5.1 (released 2026-12-25)

Tag v0.5.1 on 356519b; PRs #61-#63. The details are with their topics above
(downloads, the shell, sync) and in AGENTS.md.

- **Start:** `port.rs` takes port 8790 for a moment instead of connecting to
  it; `server.py` takes it before it imports the app, so the page's first
  request waits in line; `app/tls.py` has one TLS context for every HTTP
  client. Home on the HTPC: 1.8 s after the click, was 3.35 s.
- **The backend's life:** `backend.rs` starts it, watches it and starts it
  again when it dies; `job.rs` ends it, and mpv, with the app's process.
- **Sync:** `remote_seen.row_times` holds the time of every row on Drive, and
  what to push is decided from that. New doc first, then the old one is
  deleted.
- **Downloads:** free space first, video files only, "Disk full" is said.
- **Releases** (release.yml): tests, build (no key), sign (the key, in the
  `release` environment) and publish (the only job that can write). Exact
  versions in requirements.txt, package-lock.json and Cargo.lock.
- **Next:** docs/review-2026-12-25-v0.5.1.md §1 and §2.

## 24. v0.5.2

- **A daily copy of the database** (`app/db_copies.py`): 30 s after the start
  and then every half hour the app looks whether today's copy is there, but not
  while something plays. Tables are copied one by one in one read of the
  database, without `tmdb_cache` and `remote_seen`: about 0.4 MB, 14 are kept
  in `%LOCALAPPDATA%\HomeMedia\backups`.
- **At start** `repair()` checks the whole file (`integrity_check`, about 10 ms
  for 12 MB). Damage only in the TMDB cache or an index: rebuilt from itself,
  nothing lost. Other damage, or no file: the newest good copy, else an empty
  database. `/health` then has `database: {reason, copy}`, and the page says it
  once. The next sync reads every doc, because the copy has no `remote_seen`.
- **Home on the first opening of the day** uses saved TMDB answers of up to 7
  days old and refreshes behind them (8.1 above).
- The copy was tried with every page of a database overwritten, in four ways, and cut off
  at every page: it always started, with all rows.
