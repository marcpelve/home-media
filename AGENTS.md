# AGENTS.md - home-media

Rules and orientation for AI-assisted work in this repo. Read this first.

## What this is
A lightweight native Windows media app to replace Kodi. Tauri frontend (thin
native shell) + Python/FastAPI backend (the brain). The backend does: TMDB
metadata, Cocoscrapers source-finding, Torbox resolve + offline download,
mpv playback, watch tracking with a local SQLite source of truth synced
across machines via Google Drive (Trakt is a one-time history import).

Full design: PLAN.md. Detailed log: STATE.md. Latest handoff: HANDOFF.md.
v0.5.1 is released (faster start, safer sync, downloads and releases;
PLAN.md S23). Next is a round with a daily copy of the database and a faster
first start of the day, then 0.6.0, UI/UX improvements: the user decides
what goes in.
Improvement backlog: docs/review-2026-12-25-v0.5.1.md first (what's left
after v0.5.1), then docs/review-2026-12-24-v0.5.0.md (the 0.6.0 list), then
docs/review-2026-12-23-v0.4.5.md, then
docs/review-2026-12-19-v0.4.3.md, then
docs/review-2026-12-10-v0.4.2.md, then
docs/review-2026-12-09-v0.4.0.md, then
docs/review-2026-12-08-v0.3.0.md, then
docs/review-2026-12-07-v0.2.6.md, then
docs/review-2026-12-05-v0.2.5.md (v0.2.4-v0.2.5),
then docs/review-2026-12-05.md (v0.2.3), then
docs/review-2026-11-28.md (its progress note says what's done; refs are to
commit 6e27745, so re-check them). Each has a suggested order at the end.
Playback design and the Kodi comparison: docs/playback-smoothness.md.

## Layout
- backend/    Python FastAPI app (the brain). Entry: backend/app/main.py
- desktop/    Tauri v2 native shell. Frontend is vanilla JS/CSS/HTML in
              desktop/src/ (no framework, no bundler), one file per area,
              each with a line at the top saying what it holds. They are
              classic scripts sharing one global scope, loaded in
              index.html's order: core.js first, main.js (key handlers,
              startup) last. Code that runs while a file loads can only
              use earlier files; functions can use anything. A new file
              needs a <script> line, or the build stops.
              `npm run build` (desktop/scripts/build.cjs) copies src/ ->
              dist/ and stamps content hashes on the .js/.css files in
              index.html. Rust shell in desktop/src-tauri/src/: lib.rs
              (commands, updater, shell.log, the window's X), backend.rs
              (starts, watches and stops the backend), port.rs (is the port
              free, or is a usable backend there), job.rs (ends the backend
              with the app).
- scripts/    dev-PC helpers: build-test.bat (build a pushed branch in
              the reusable C:\ai\repos\home-media-test worktree),
              sync-main.bat (after a release: main = origin/main, prune
              merged branches + worktrees, rebuild main), measure.ps1
              (memory/CPU per scenario), measure_home.py (Continue Watching
              load, old vs new), hdr_check.py (HDR state per display),
              mpv_news.py (what changed in mpv since our pin),
              anime_survey.py (how TMDB lays out anime seasons),
              anime_source_probe.py (which anime sources answer),
              update-python-packages.bat ("Python" below),
              scrape_timing.py (time per source provider).
              The test worktree has no venv: run Python scripts with
              C:\ai\repos\home-media\backend\.venv\Scripts\python.
- desktop/tests/  headless browser tests (Playwright), all faked (no
              backend). run_all.py serves desktop/src on a free port and runs
              every smoke_*.py; build-test.bat runs it as step 3/7
              (SKIP_BROWSER_TESTS=1 skips).
              A test that needs a real backend sets REQUIRES_DEV_BACKEND = True
              and is skipped there.
- data/       runtime (dev): SQLite DB, caches, downloads (gitignored).
              The installed app uses %LOCALAPPDATA%\HomeMedia instead.
- backend/.env  secrets - gitignored. NEVER commit, NEVER print, NEVER sync.
- .github/workflows/release.yml  tag `v*.*.*` -> tests, build (with the
              pinned mpv), sign, publish. Started by hand it is a trial run:
              everything but publish. Only the sign job has the signing key,
              only publish can change releases: keep it that way. The build
              job builds in the Google client from the DRIVE_CLIENT_*
              repository secrets (app/drive_client.py).
- .github/workflows/tests.yml  every push except .md-only ones: backend
              tests and the shell's Rust tests on Windows, browser tests on
              Linux, and the pinned mpv.exe itself on Windows ("mpv" below). A
              push that doesn't compile fails here. A test that measures
              time needs a wide gap: those machines stall for seconds.
- gh-pages branch  the website Google's sign-in screen links to
              (https://marcpelve.github.io/home-media/: index.html,
              privacy.html, terms.html). Only those files; keep it. No
              contact email on the pages (the user's choice).
- Logs (installed app): %LOCALAPPDATA%\HomeMedia\logs\shell.log + backend.log
              (backend/app/logsetup.py; frozen builds only - dev uvicorn
              logs to the console).

## Python
- Python 3.14 everywhere: this box, GitHub's tests and releases (3.14.6 or
  newer). Venv lives at backend/.venv.
- Create venv:   py -3.14 -m venv backend/.venv
- Install deps:  backend/.venv/Scripts/pip install -r backend/requirements.txt -r backend/requirements-dev.txt
  then once `backend/.venv/Scripts/python -m playwright install --only-shell chromium`.
  build-test.bat and sync-main.bat do both by themselves (sync-main without
  the browser).
- Packages: requirements.in and requirements-dev.in are the lists to edit. The
  .txt files are made from them, with exact versions and checksums, and
  releases, GitHub's tests and the venv all install those: never edit them.
  To get newer versions, about once per release: on a branch in a worktree,
  `scripts\update-python-packages.bat`, commit both .txt files, push, and build
  it like any change. It skips versions younger than 7 days.
- Run backend:   from backend/ ->  .venv/Scripts/python -m uvicorn app.main:app --host 127.0.0.1 --port 8790
- Run tests:     backend/.venv/Scripts/python -m pytest backend/tests -q
  The whole folder runs in up to 8 processes (pytest-xdist, set in
  tests/conftest.py); one file runs in one. `-n 0`: always one.
- Writing tests: they run next to each other on a busy PC. Wait for the thing
  itself (an event, a row, a response), with a generous limit, never for a
  fixed time. To show that something does NOT happen, let whatever would
  cause it finish first. Break the code once to see the new test fail.
  Browser tests: hm_fakes.py has the helpers (wait_until, settle, freeze) and
  says when to use which; no wait_for_timeout.

## Building & testing the packaged app
- Releases come from CI only (tag push). Never upload a local build to a
  GitHub release - v0.2.1's setup.exe was a local Python 3.14 build that
  didn't match its updater files.
- Local build: PyInstaller (backend.spec) -> copy backend/dist/home-media to
  desktop/src-tauri/resources/home-media -> desktop/src-tauri/build-tauri.bat
  (it runs `npm run build`, which also bundles the pinned mpv).
  build-test.bat also leaves an installer in
  target\release\bundle\nsis\Home Media_<version>_x64-setup.exe.
- A release candidate measured against a release (measure.ps1 on the HTPC)
  has the same mpv as CI since 0.5.0 (every build does, "mpv" below).
  On the HTPC, install with "Do not uninstall" ("Add/Reinstall components"
  when the version number is the same), and install the official
  setup by hand after the release (same version: the updater won't). Files
  and logs go over SSH: "Testing on the HTPC" below.
- desktop.exe REUSES a backend already on 127.0.0.1:8790 (one that answers
  /health and isn't stopping). "Works on the dev PC" proves nothing about the
  bundled backend unless the dev uvicorn was stopped first. Check shell.log:
  "started backend pid ..." vs "reusing"; "port check: ..." says what was
  there and how long that took.
- Don't hand-bump `?v=` in index.html; the build stamps content hashes.
- Cloud sync is optional: nothing Drive-related may raise out of startup or
  the sync loop (an expired sign-in once killed the backend at launch).

## mpv
- One pinned build for releases, local builds and running from source:
  backend/app/mpv_pin.json. `npm run build` downloads it once into
  desktop/.mpv/, checks its sha256 and puts it next to the backend
  (desktop/scripts/mpv.cjs). A build without it fails.
- The installed app only ever starts that one. backend.log has the version
  at every start, with a warning when it's another; so does Settings > About.
- mpv's settings folder is the app's own (%LOCALAPPDATA%\HomeMedia\mpv,
  data/mpv in dev), normally empty: a personal %APPDATA%\mpv is ignored (the
  user's choice, 2026-12-24). Don't use --no-config for it: that also turns
  off mpv's shader cache.
- To change mpv: on a branch, change every value in mpv_pin.json. `sha256` is
  the archive's, `files` those of the unpacked files, from a download you
  checked. The push runs backend/check_mpv.py on GitHub (Windows, "Player"):
  the real mpv.exe with our options, play next's buttons and Low spec's
  switch. It can't judge smoothness, HDR or lip sync: the user compares old
  and new on both PCs. Merging copies the archive to our "mpv-builds"
  pre-release (mpv-mirror.yml), for when shinchiro deletes it.
- mpv-news.yml looks once a month for changes since the pin that touch our
  playback, and keeps them in one GitHub issue (scripts/mpv_news.py).

## Backend API (local, loopback only)
- Health:  GET http://127.0.0.1:8790/health
- Full surface: PLAN.md S9.

## The dev dashboard (since 2026-12-24)
The user runs the repeated steps from a window with buttons, on the dev PC
(C:\ai\repos\home-media\dev\, git-ignored: never commit it). An agent can't
press them, but can read its logs. The usual path, details in the sections
below:
1. Push a branch, no PR. Wait for the GitHub tests, then say it's ready.
2. The user builds it (Build selected) and tests on the dev PC (Open test
   build).
3. If the HTPC matters: the user sends the build (Send test build), installs
   and tests at the TV, then gets the logs (Get HTPC logs). Read the logs, and
   ask what the user saw.
4. The user confirms; open the PR with the results; the user merges.
5. The user cleans up: Sync main, Delete finished, Clean up HTPC.
6. Release: the version PR, then the user's Tag release and Sync main.

It runs scripts\build-test.bat and scripts\sync-main.bat and reads what they
print ("=== [2/7] name (time)", "Built: ", "SKIPPED"). Before changing that
output or the paths they use, tell the user. Without the dashboard, the same
scripts and commands work by hand.

Logs, all on the dev PC (shell.log and shell-htpc.log are in UTC, the rest in
local time):
- dev\dashboard.log: clicks, answers, results, times.
- dev\logs\: full output of the last 40 builds and syncs. Look here first when
  a build failed. Only what was started from the dashboard is there.
- %LOCALAPPDATA%\HomeMedia\logs\: the app on the dev PC, test builds too.
- logs\backend.log and logs\shell-htpc.log in the main checkout: the HTPC, as
  of the last Get HTPC logs. Check the times before relying on them.

## Testing before a PR (agreed 2026-12-05)
1. Try runtime experiments first where possible (mpv's console: open it with
   the backtick key, then e.g. `set d3d11-flip no`).
2. Push code to a branch, with no PR yet. The user builds it on the dev PC
   from the dashboard, or with `scripts\build-test.bat <branch>` (separate, reusable worktree; runs
   the backend and browser tests first). Run it from the main checkout,
   never from C:\ai\repos\home-media-test: the checkout in step 1 would
   replace the running script (it now refuses). build-tauri.bat only builds the main checkout.
   It skips what hasn't changed: the backend tests, PyInstaller and staging
   when backend/ is the tree already staged in the worktree, and the browser
   tests when desktop/src and desktop/tests last passed as they are (tree
   hashes in %TEMP%\home-media-build-test.backend/.frontend). `set FORCE=1`
   runs every step. run_all.py runs the browser tests several at a time,
   by the number of cores (HM_TEST_JOBS=1 runs them one by one) and reruns a failed one alone,
   naming it in the summary. The script runs from the main checkout, so a
   change to build-test.bat itself takes effect once main has it.
3. The user tests the build on the dev PC. Close Home Media and any dev
   uvicorn first.
4. Open the PR only after the user confirms, with the results in it.
5. Backend tests alone aren't enough for frontend changes: 272 passing tests
   missed a Now Playing bug that stopped all progress saving (see
   docs/review-2026-12-05.md §5.1). Add or extend a headless browser test
   (desktop/tests/) for UI changes and run it before handing over a build.
   smoke_quit.py shows the cheap kind: fake the backend with page.route and
   stub `window.__TAURI_INTERNALS__.invoke`, so no backend is needed.
6. Commits are under the user's name (Marc Pelve) with the GitHub no-reply
   address `8886099+marcpelve@users.noreply.github.com` (GitHub refuses a
   push with the private gmail address, GH007), with no AI co-author or
   session lines. PRs opened through Claude's GitHub access get a "Generated
   by Claude Code" footer appended; the user deletes it in the browser.
7. Fixes from one test round ship together as one PR (a release branch):
   separate fix branches all add STATE.md entries and conflict on merge.

## Testing on the HTPC
The HTPC is reachable with `ssh htpc` (Windows, commands run in cmd; wrap
PowerShell as `powershell -Command "..."`). Its test folder is
AppData\Local\hm-test, relative to the user folder where SSH starts.
Don't create folders anywhere else.

A test build normally goes there with the dashboard's Send test build, the
logs come back with Get HTPC logs, and Clean up HTPC does step 5. The steps
below are for anything else (a script, a comparison of several builds), or
when the user asks for them.

App logs on the HTPC: AppData\Local\HomeMedia\logs

1. Copy any needed files with `scp <file> htpc:AppData/Local/hm-test/`.
   Files the user downloads for this go in his Downloads\hm-send folder, so
   start his commands with `cd ~\Downloads\hm-send`.
2. Write the manual steps to steps.html (numbered, large text, copy button
   on each command) and copy it to htpc:AppData/Local/hm-test/steps.html.
   Don't have commands pasted into Windows+R, and don't let a script open
   Home Media: Defender takes that for an attack and stops the backend
   (2026-12-24). Open PowerShell from the Start menu, and the app from its
   own icon.
3. Note the HTPC's current time, then STOP and wait for me to do the test.
   Don't launch the app over SSH; its window won't show on the TV.
   Never judge picture quality or smoothness yourself; ask me what I saw.
4. When I say done, copy the logs to .\logs\. Don't read whole log files.
   Search them for errors, warnings and the time window of the test, then
   read only those sections alongside what I reported.
5. Once the logs are copied back, delete everything you put in hm-test
   except steps.html.

Ask before installing, deleting or changing settings on the HTPC, except
for the hm-test cleanup in step 5.

## Releasing and wrapping up
1. Bump the version in five files: desktop/package.json,
   desktop/package-lock.json (two places), desktop/src-tauri/tauri.conf.json,
   desktop/src-tauri/Cargo.toml, and the `desktop` package in Cargo.lock.
   Open a release PR (release/vX.Y.Z). After changes to release.yml, the user
   can do a trial run once it's merged: on GitHub, Actions > Release > Run
   workflow. It publishes nothing. From main it tests the build and stops at
   Sign, because the `release` environment is limited to `v*` tags; picking
   the last release's tag tests signing too, with that tag's release.yml.
2. After the user merges, the user pushes the tag (Claude's GitHub access
   can't push tags) with the dashboard's Tag release, or: `git tag -a vX.Y.Z -m "Home Media vX.Y.Z"` on main, then
   `git push origin vX.Y.Z`.
3. Check the release: workflow green, published (not a draft) and marked
   Latest, assets = Home.Media_X.Y.Z_x64-setup.exe, its .sig and latest.json
   (no .nsis.zip since 0.5.1: no version ever used it); latest.json's version
   matches and its url downloads. A draft means Publish stopped halfway:
   Re-run failed jobs replaces it.
4. The user deletes the merged branches on GitHub (the dashboard's Delete
   finished, or the branch's PR page). gh-pages stays.
5. The user runs Sync main, or `scripts\sync-main.bat`, on the dev PC (parity + cleanup +
   rebuild of main).
6. Update the docs: HANDOFF.md (rewrite), STATE.md (dated entries at the end
   of "Done", plus Decisions and "Already tried"), PLAN.md (as-built notes),
   PROGRESS.md (releases, done, open), README.md (user-facing changes), this
   file (new rules), and a new docs/review-<date>[-<version>].md for local
   agents. Dates are the user's local date.
7. If a release changes what the app does with Google data, update
   privacy.html on gh-pages too.

Going back after a bad release (the user does it):
1. On GitHub, edit the bad release and tick "Set as a pre-release". The app
   is then offered the version before it (check that it now says "Latest").
2. The updater never goes back by itself: on each PC that has the bad one,
   close the app and run the setup .exe of the version before it.
3. The older version opens today's database (checked up to 0.5.0; 0.5.1 only added a column).
4. Fix it in a new version number. Never reuse or move a tag.

### Changing the signing key
An installed app accepts only updates signed with the key it was built with
(`pubkey` in tauri.conf.json). So a new key takes two releases, and the
user does everything that touches the private key; never ask for it.
1. The user makes the pair (`tauri signer generate`) and keeps the private key
   and its password in the password manager. Only the .pub text goes into
   `pubkey`, in the release PR.
2. That release is still signed with the OLD key. Its secrets stay as they are.
3. When every PC runs it (Settings > About: that version, no "Test build"):
   the new key and password become secrets of the `release` environment, a
   trial run from that release's tag proves them, and the old repository
   secret is deleted. The DRIVE_CLIENT_* secrets stay.
4. A PC that missed that release refuses the next one ("signature" error, the
   old version keeps working): run the newest setup .exe there by hand.
The Sign job stops, before anything is published, when the key isn't the one
that the version out now accepts.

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
- mpv opens only the link or file it's given: `--access-references=no`
  (BASE_ARGS) also blocks playlists, HLS (.m3u8) and linked mkv chapters. A
  new kind of stream that needs them won't play until that's reconsidered.
- An mpv command can carry a signed link: log its name, never its arguments.
- Don't swallow errors on calls that save data (`.catch(() => {})`). At least
  log them.
- A migration that rewrites rows must back up the DB first (see
  db._backup_before_type_migration).
- Sync never deletes rows. To undo something (unmark watched), write a newer
  row that says so (completed 0, position 0, fresh updated_at); a deleted row
  comes back from another PC's doc. A save that changes a row takes its time
  from `watch.newer_than`, not a plain now: the row's time can be ahead of
  this PC's clock.
- Sync never writes over a doc it can't merge: one from a newer version of the
  app, or with values of the wrong kind (`storage.doc_problem`). A new kind of
  value in an existing field needs a higher `DOC_VERSION`; a new optional
  field doesn't.
- Build API test fixtures from the API's docs or a captured response, never
  from the code under test: the Trakt import's fixtures copied the parser's
  wrong assumptions, so tests passed while it imported nothing.
- Torbox's plain `mylist` is server-cached. After createtorrent, poll the
  returned torrent_id with bypass_cache=true.
- Continue Watching orders by when something was watched (completed_at), not
  updated_at: a Trakt import stamps updated_at with the import time.
- A card's Enter is handled in a document capture listener (menus.js): a tap activates on key release, a 1.4 s hold opens the menu.
  New card types get a menu by setting `card._ctxMenu`.
- The frontend has no `window.__TAURI__` (withGlobalTauri is off). Reach the
  shell only through `tauriInvoke` (core.js) and `#[tauri::command]`s
  registered in lib.rs's `generate_handler!`; app commands need no
  capability. WebView2 ignores `window.close()`: quit through `quit_app`.
- server.py takes the port before it imports the app, so requests wait in line
  until it's ready. A port that accepts connections doesn't mean the backend
  is ready: ask /health, with a time limit.
- The shell starts a backend that dies again, at most twice in 10 minutes
  (backend.rs), and closes the mpv it left behind. Exit code 0 means it was
  asked to stop, so it isn't started again: a failure must not exit with 0.
  A reused backend isn't watched. `api()` (core.js) waits for the new one and
  repeats a GET, never anything else.
- Ending the app must always end all of it (the user, 2026-12-25): the backend
  and its mpv are in a job object that ends with the app's process (job.rs).
  Never start anything that outlives the window, starts the window again, or
  starts with Windows.
- Every `httpx.Client(...)` in the app gets `verify=tls.context()`
  (app/tls.py): each context of its own reads all certificates again
  (0.2 s on the HTPC). tests/test_tls.py fails without it.
- The TMDB cache may fail (a damaged database): `_cache_*` in tmdb.py log it
  and go on. Code that reads `tmdb_cache` itself must do the same.
- The database is copied once a day to backups/ next to it, and a start puts
  the newest copy back when it's missing or damaged (app/db_copies.py). The
  copies hold the keys too: never print, send or commit one. Never replace a
  database for any other error (locked, disk full), and never delete one: the
  old files go to backups/damaged-<date>. A new table is copied by itself; one
  that can be made again belongs in `LEFT_OUT`.
- Only Home's own requests may use expired TMDB answers without waiting
  (`with saved_answers_first():` in the route). What decides which episode
  plays or gets downloaded must wait for the new one. A row on Home that
  changes by itself keeps its cards (`updateCards` in menus.js), so the
  highlight can't end up on another title.
- The shell's `backend::stop` asks the backend to stop (POST /shutdown) and
  kills it only after 5 s, so the lifespan shutdown (final save, pusher
  flush) normally runs. Still, anything that must happen before exit (save,
  sync) goes through the API first, as the power button and the window's X
  do (`exitAndSync` in quit.js): a stuck backend is killed.
- Leaving the app pushes only the titles changed on this PC (`leave_sync`),
  never a full sync: a whole-doc push of a title you didn't touch could
  overwrite newer progress from the other PC.
- Settings is a registry (`SETTINGS` in settings.js): categories, each with
  sections `{id, title, load}`. A new setting is a section there plus a
  loader that looks its panel up by id and does nothing when it's absent.
  Settings moves real DOM focus itself (`settingsKeydown`); `focusables()`
  returns nothing while it's open.
- Languages are set over IPC on every /play (`set_track_prefs`), not as
  launch options: an option the bundled mpv rejects at launch stops mpv
  from starting.
- HDR switching (`app/hdr.py`) changes a real Windows setting. It only
  undoes what it did (a marker in the settings table, cleared on restore
  and at the next launch). Tests must never reach a real display:
  tests/conftest.py gives the app a switcher with no display API.
- Backend and browser tests run on Windows too (build-test.bat): no
  Linux-only assumptions (os.name, zoneinfo without tzdata, timing).
- Anime numbers are display-only (app/seasons.py): store, sync, dedupe and
  delete by TMDB's season/episode; convert only for labels, file names and
  searches. The frontend's seasonSel/episodeSel `.value` is TMDB's,
  `.label` is the shown number.
- For parallel work where an item may fail, use one future per item, not
  `pool.map`: its iterator stops at the first exception (the 2026-12-09
  sync bug pushed 30 unread titles).
- Google Drive: the app asks only for `drive.file` (drive_auth.DRIVE_SCOPE),
  so it sees only files its own OAuth client created. Don't widen the
  scope (full Drive is restricted and needs Google's verification), and
  don't change the OAuth client, neither the one built into releases from
  the DRIVE_CLIENT_* secrets nor one a PC has stored (a new one can't see
  the HomeMedia folder). Never print either value. Drive reads allow 15 s and retry once (storage.DRIVE_TIMEOUT);
  writes are never retried.
- Anime = Animation (genre 16) + Japanese (original language ja or origin
  country JP), in one place per side: `seasons.is_anime` (backend) and
  `tmdbIsAnime` (home.js). Tabs filter with `filterByCat`. A row built from
  "the last thing watched" must pick per tab (`recommendations.CATS`,
  `recsTabKey`): filtering one list by tab left tabs empty.
- Low spec HDR (app/hdr_lowspec.py) changes mpv options at runtime (`vo`,
  the fast profile). Anything that does must call
  `MpvClient.mark_needs_fresh_start`, or the next file inherits them. Read
  docs/playback-smoothness.md ("HDR on an SDR screen") before changing it.
- Play next (app/play_next.py): on_tick and on_eof run on the watcher's
  thread under its lock, so they must never wait. What a new mpv script or
  message needs: app/mpv_scripts/ (bundled by backend.spec), `hm-` message
  names, and an offer id, since an answer can arrive after its buttons.
  Between two episodes there is no session (`_handover`): state() still says
  playing, and HDR stays on until the next file decides.
- Test data comes from real data: an invented season name once made a
  test pass that the real page failed. scripts/anime_survey.py's output
  (on the dev PC, %LOCALAPPDATA%\HomeMedia\logs\anime_survey.json) has
  TMDB's real seasons and groups for 330 anime.

## Edit-scope rules
- One task = one git worktree. Never edit in the primary checkout
  (C:\ai\repos\home-media). Work in your assigned worktree directory.
- Don't use `git stash` while several worktrees are in use: the stash is
  shared by every worktree, so another track can pop your changes. Copy
  files aside or restore them with `git show HEAD:<path>` instead.
- backend/ changes stay in backend/; frontend changes in desktop/.
- Do NOT touch backend/.env. Do NOT add secrets to any tracked file. The
  installed app keeps TMDB/Torbox/Drive credentials in the DB settings
  table - never print those values either.
- Cocoscrapers (vendored under backend/app/coco/) is READ-ONLY. Adapt it via
  kodi_stub.py - never edit the library's own files. One deliberate
  exception exists: the piratebay.py shadowed-import fix (commit 88b0242);
  re-apply it if the vendored copy is ever refreshed.
  Never "fix" the functions in its modules/client.py that work with code from
  a page, even if they look broken: they must stay as they are. Look at them
  again whenever the vendored copy is refreshed.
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
