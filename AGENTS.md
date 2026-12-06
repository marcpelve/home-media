# AGENTS.md - home-media

Rules and orientation for AI-assisted work in this repo. Read this first.

## What this is
A lightweight native Windows media app to replace Kodi. Tauri frontend (thin
native shell) + Python/FastAPI backend (the brain). The backend does: TMDB
metadata, Cocoscrapers source-finding, Torbox resolve + offline download,
mpv playback, watch tracking with a local SQLite source of truth synced
across machines via Google Drive (Trakt is a one-time history import).

Full design: PLAN.md. Detailed log: STATE.md. Latest handoff: HANDOFF.md.
Improvement backlog: docs/review-2026-12-05.md first (review of the v0.2.3
work, with a suggested order), then docs/review-2026-11-28.md (its progress
note says what's done; refs are to commit 6e27745, so re-check them).
Playback design and the Kodi comparison: docs/playback-smoothness.md.

## Layout
- backend/    Python FastAPI app (the brain). Entry: backend/app/main.py
- desktop/    Tauri v2 native shell. Frontend is vanilla JS/CSS/HTML in
              desktop/src/ (main.js, no framework, no bundler);
              `npm run build` (desktop/scripts/build.cjs) copies src/ ->
              dist/ and stamps content hashes on main.js/styles.css in
              index.html. Rust shell (sidecar spawn/kill, shell.log,
              updater) in desktop/src-tauri/src/lib.rs.
- data/       runtime (dev): SQLite DB, caches, downloads (gitignored).
              The installed app uses %LOCALAPPDATA%\HomeMedia instead.
- backend/.env  secrets - gitignored. NEVER commit, NEVER print, NEVER sync.
- .github/workflows/release.yml  tag `v*.*.*` -> build, bundle pinned mpv,
              sign, publish.
- Logs (installed app): %LOCALAPPDATA%\HomeMedia\logs\shell.log + backend.log
              (backend/app/logsetup.py; frozen builds only - dev uvicorn
              logs to the console).

## Python
- Python 3.14 on this box (the plan said 3.11); CI builds with 3.12. Both
  work for our stack. Venv lives at backend/.venv.
- Create venv:   py -3.14 -m venv backend/.venv
- Install deps:  backend/.venv/Scripts/pip install -r backend/requirements.txt
- Run backend:   from backend/ ->  .venv/Scripts/python -m uvicorn app.main:app --host 127.0.0.1 --port 8790
- Run tests:     backend/.venv/Scripts/python -m pytest backend/tests -q

## Building & testing the packaged app
- Releases come from CI only (tag push). Never upload a local build to a
  GitHub release - v0.2.1's setup.exe was a local Python 3.14 build that
  didn't match its updater files.
- Local build: PyInstaller (backend.spec) -> copy backend/dist/home-media to
  desktop/src-tauri/resources/home-media -> desktop/src-tauri/build-tauri.bat
  (it runs `npm run build` and bundles C:\ai\mpv\mpv.exe).
- desktop.exe REUSES anything already on 127.0.0.1:8790. "Works on the dev
  PC" proves nothing about the bundled backend unless the dev uvicorn was
  stopped first. Check shell.log: "started backend pid ..." vs "reusing".
- Don't hand-bump `?v=` in index.html; the build stamps content hashes.
- Cloud sync is optional: nothing Drive-related may raise out of startup or
  the sync loop (an expired sign-in once killed the backend at launch).

## Backend API (local, loopback only)
- Health:  GET http://127.0.0.1:8790/health
- Full surface: PLAN.md S9.

## Testing before a PR (agreed 2026-12-05)
1. Try runtime experiments first where possible (mpv's console: open it with
   the backtick key, then e.g. `set d3d11-flip no`).
2. Push code to a branch, with no PR yet. Build it on the dev PC in a separate
   test worktree. Note: build-tauri.bat `cd`s into the main checkout
   (C:\ai\repos\home-media), so a worktree build must run its own steps
   (PyInstaller -> copy to resources\home-media -> mpv -> `npm run build` ->
   `npx tauri build`).
3. The user tests the build on the dev PC. Close Home Media and any dev
   uvicorn first.
4. Open the PR only after the user confirms, with the results in it.
5. Backend tests alone aren't enough for frontend changes: 272 passing tests
   missed a Now Playing bug that stopped all progress saving (see
   docs/review-2026-12-05.md §5.1).
6. Commits are under the user's name (Marc Pelve), with no AI co-author or
   session lines.

## Domain rules that bit us
- A title is (tmdb_id, type). TMDB reuses numbers across movies and shows
  (tv 79744 The Rookie / movie 79744 Susanna tutta panna). Never store, look
  up, sync or cache a title by id alone:
  - backend: pass `type` to watch/library/downloads/sync helpers and use
    `client.title_typed`;
  - frontend: send `type` on every call, and build detail-cache keys only with
    `detailKey(id, type)`.
- `watch_progress.title_id` and `downloads.title_id` hold the TMDB id, not
  titles.id.
- mpv launch options live in BASE_ARGS / PLAYBACK_MODES (backend/app/mpv.py).
  Read docs/playback-smoothness.md before changing them. Measure with mpv's
  stats (`i`: estimated vs specified refresh, Mistimed/Delayed) and PresentMon,
  not by eye alone.
- Don't swallow errors on calls that save data (`.catch(() => {})`). At least
  log them.
- A migration that rewrites rows must back up the DB first (see
  db._backup_before_type_migration).

## Edit-scope rules
- One task = one git worktree. Never edit in the primary checkout
  (C:\ai\repos\home-media). Work in your assigned worktree directory.
- backend/ changes stay in backend/; frontend changes in desktop/.
- Do NOT touch backend/.env. Do NOT add secrets to any tracked file. The
  installed app keeps TMDB/Torbox/Drive credentials in the DB settings
  table - never print those values either.
- Cocoscrapers (vendored under backend/app/coco/) is READ-ONLY. Adapt it via
  kodi_stub.py - never edit the library's own files. One deliberate
  exception exists: the piratebay.py shadowed-import fix (commit 88b0242);
  re-apply it if the vendored copy is ever refreshed.
- The API only accepts browser requests from the Tauri webview and local
  dev origins (ALLOWED_ORIGINS / ALLOWED_ORIGIN_REGEX in backend/app/main.py;
  anything else gets 403). If the frontend's origin changes, update that
  allowlist - never go back to a wildcard.
- The orchestrator (Hermes) owns AGENTS.md, STATE.md, README.md, PLAN.md.
  A delegated coding task should not rewrite those.

## Reading selectively (this box)
- The terminal here is git-bash (POSIX), not PowerShell. Use `ls`, `grep`,
  `head`/`tail`, single-quoted strings.
- Search before opening: search_files (ripgrep-backed), not read-every-file.
- Cap output: pipe long logs/test runs through `| tail -n 50` or `Select-String`.
- Read line ranges, not whole files, when only part matters.

## Conventions
- Comments explain WHY (a tradeoff, a constraint, a worked-around bug), not
  what the code does.
- Every module/script gets a header comment: purpose + how it's used.
- Commit often, atomic, message says what + why. Never commit secrets.
- Verify before reporting done: run the tests, hit the endpoint, check the
  artifact. A self-report is not proof.
