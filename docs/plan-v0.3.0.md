# home-media v0.3.0: detailed plan

Agreed with the user on 2026-12-07. Summary, decisions and scope: PLAN.md
S17. This file is the per-item design: for each item, what happens today
(with file and line references to `main` @ `411fafc`), the change, the edge
cases, the tests, how the user checks it, and what it depends on. Line
numbers drift as work lands: re-check them before editing.
Effort: **S** < 1 hr · **M** a few hours · **L** a day or more.

## How to work through it
- Work round by round, in the order below. Each round ships as **one release
  branch** (AGENTS.md, "Testing before a PR"): push the branch, the user
  builds it with `scripts\build-test.bat <branch>` and tests it, and the PR
  opens only after they confirm.
- Every item lists the tests that must fail before the change and pass
  after it. UI changes get a headless browser test in `desktop/tests/`,
  faked like `smoke_quit.py` (`page.route` for the backend, a stub for
  `window.__TAURI_INTERNALS__.invoke`), so it runs without a backend.
- Keep the app light: no new runtime dependencies unless an item says so,
  no new polling where an event or a cache will do, and measure anything
  that claims to be faster.
- Tick items off in PROGRESS.md and add dated STATE.md entries as rounds
  land.

## Order
| Step | Items |
|------|-------|
| Before round 1 | 23 (v0.2.6 resource baseline on the HTPC) |
| Round 1, foundations | 6 + 17, 3, 8 + 18, 7 + 15 + 20 + 16 |
| Round 2, settings + playback flow | 21, 12 + 24, 14, 2, 9, 13, 1, 4, 5 + 19 |
| Round 3 | 10, 22, 11, 23 (release-candidate check) |
| Release | bump to 0.3.0 (AGENTS.md, "Releasing and wrapping up") |

## Round 1: foundations (with item 23 before it)

**Order of work:**
1. 23 (the measuring script, so the user can take the v0.2.6 baseline first).
2. 6 + 17 (mpv lock, the backend watcher, the Drive push off the loop).
3. 3 (end of file, built on the watcher's state).
4. 8 + 18 (shutdown paths, one sync at a time).
5. 7 + 15 + 20 + 16 (downloads: one migration adds `season` and `error`
   together).

**Shared files:**
- `backend/app/main.py` lifespan: 6, 8, 16.
- `backend/app/downloads.py`: 7, 15, 16, 20.
- `backend/app/db.py`: 7, 16.
- `desktop/src/main.js`: 3, 7, 8.
- `desktop/src-tauri/src/lib.rs`: 8.
- `backend/app/sync.py`: 17, 18.

**Riskiest:**
- **6:** a second thread on mpv's single named pipe. `PipeTransport` has one
  reader thread and assumes one caller at a time (`mpv.py` L1-17).
- **8:** graceful backend stop on Windows.

**Correction to the agreed plan (item 6):** mpv events are only read while a
command is waiting for its reply (`MpvClient.command`, `mpv.py` L364-376);
anything else goes into `_events`. So the backend watcher **polls every 2 s
in-process** (no HTTP; same cadence the UI uses now) and picks
`end-file`/`idle` events out of that queue. Observing `time-pos` would push
an event per frame, which is heavier, not lighter.

### 23. Measuring script (design only) · S
- **Now:** nothing.
- **Change:** `scripts/measure.ps1 -Label <name> -Seconds 60`.
  - Samples every 1 s: `desktop.exe`, `home-media.exe`, `mpv.exe`, and the
    `msedgewebview2.exe` children of `desktop.exe` (the webview's memory lives
    there). Find them by walking `Win32_Process.ParentProcessId` from
    `desktop.exe`, so Edge or other apps' webviews don't count.
  - Records the working set and private bytes, and CPU % from
    `TotalProcessorTime` deltas ÷ logical cores.
  - Prints average and peak per group, and appends a CSV row to
    `%LOCALAPPDATA%\HomeMedia\logs\measure.csv`.
  - The user runs it once per scenario: idle Home, browsing, playing, and
    downloading.
  - Results go in `docs/perf-baseline.md` (v0.2.6 now, 0.3.0 RC later).
- **Edge cases:** mpv not running (report 0); the webview restarting
  mid-sample (re-resolve the children each tick); runs on the HTPC without a
  repo checkout (a single file, copied over).
- **Tests:** none automated; a dry run on the dev PC.
- **User check:** run it on the HTPC with v0.2.6 for the 4 scenarios, then
  paste the summary.
- **Depends on / touches:** nothing. Ship it first, ahead of the round-1
  branch (a docs/scripts PR).

### 6. Progress tracking in the backend + mpv command lock · M
- **Now:**
  - Saving is driven by the Now Playing screen: a 2 s poll plus a save every
    10 s (`main.js` L2213-2235). Every `render*` calls `stopPlayPoll()`, so
    browsing during playback stops autosave.
  - `/play` doesn't know what's playing: `PlayRequest` has only
    `url/file_path/start_seconds` (`routers/play.py` L25-28).
  - `/play/progress` (L121-145) saves `_position_to_save` and schedules the
    push.
  - `MpvClient` has no lock: `command` does write-then-read loops (L364-376),
    and FastAPI runs the sync `/play/*` routes in a thread pool.
- **Change:**
  - **Lock:** `MpvClient` gets a `threading.RLock`. Hold it in `command()`,
    `start()`, `stop()` and `ensure_running()`; RLock, because `stop()` calls
    `command(["quit"])`.
  - **`/play` knows the title:** `PlayRequest` gains optional `title_id`,
    `type`, `season`, `episode`. When set, `/play` starts a `PlaybackSession`.
  - **New `app/playback.py`, `PlaybackWatcher`:** one daemon thread per
    session, so the app doesn't keep a long-lived thread.
    - Every 2 s, under the lock, it reads `time-pos`, `duration`, `pause` and
      `idle-active`, and drains `_events`.
    - It keeps `state = {playing, idle, ended, time_pos, duration, pause}`.
    - It saves through `watch.upsert_progress` (same `COMPLETE_FRACTION`
      0.90): every 10 s of movement, on a pause transition, and on end
      (`end-file` with reason `eof`, or `idle-active` true after playing).
    - It also saves when the process dies, using the last position.
    - It calls `pusher.schedule(push_key_for(...))` (already thread-safe,
      `sync.py` L681), then ends the session.
  - **`/play/position`** returns the watcher's cached `state`, so the UI poll
    no longer touches the pipe at all.
  - **`/play/quit`** saves through the watcher, then stops.
  - **`/play/progress`** stays as a no-op-safe compatibility path.
  - **Frontend:** remove the autosave from Now Playing (it only displays),
    and send `title_id/type/season/episode` from `pickSource` (L2059) and
    `playLocal` (L870).
- **Edge cases:**
  - A new `/play` while a session runs: save and close the old session first.
  - mpv killed by its own `q`: the process exits, so save the last position.
  - `duration` unknown (live/remote stall): never mark complete.
  - A reused backend with an old frontend (no `title_id`): no session, and
    the old `/play/progress` still works.
  - A pinned-mpv check: confirm the `idle-active` property and the
    `end-file` event's `reason` field in the shinchiro 20261111 build
    (documented mpv IPC; verify with `e2e_mpv.py`).
- **Tests:**
  - `test_mpv.py`: two threads calling `get_property` concurrently on the
    in-memory transport get their own replies (fails without the lock:
    request_ids cross).
  - New `test_playback.py` with a fake client: the watcher saves at +10 s,
    on pause, on eof (completed at ≥90%), and on process death; no save
    when `duration` is None.
  - `test_play.py`: `/play` with a title starts a session; `/play/position`
    returns cached state without calling mpv.
  - Browser: `smoke_nowplaying.py` (faked): Now Playing makes no
    `/play/progress` calls.
- **User check:** play an episode, go back to Home for a minute, then
  quit mpv with `q`. Continue Watching shows the right resume point, and
  backend.log shows `watcher: saved <key> pos=…` (log at DEBUG, with one INFO
  line at session end).
- **Depends on / touches:** 3 and 17. Files: `mpv.py`, `routers/play.py`,
  `main.js` (Now Playing, `pickSource`, `playLocal`), `main.py` (watcher
  wiring).

### 17. Drive push off the event loop · S
- **Now:** `ProgressPusher._fire` (`sync.py` L701-710) runs from
  `call_later` on the loop thread and calls blocking `push_title` (token
  refresh, Drive delete + create). `flush` (L716-733) does the same inside a
  coroutine.
- **Change:**
  - `_fire` → `self._loop.create_task(asyncio.to_thread(self._push_one, key))`.
  - `flush` → `await asyncio.to_thread(...)` per key (or one thread for the
    batch).
  - Keep the debounce and the per-title writer lock in `storage.py`.
  - Replace both `except Exception: pass` with
    `log.warning("push %s failed: %s", key, e)` (also v0.2.6 review §1.4).
- **Edge cases:** a push still running at shutdown: `flush` awaits the
  in-flight tasks (track them in a set).
- **Tests:** `test_sync_pusher.py`: a fake backend that sleeps 0.5 s; while
  `_fire` runs, a concurrent `asyncio.sleep(0)`-based coroutine still
  progresses. A failing push logs a warning (caplog).
- **User check:** mark a season watched, then keep browsing for 30-40 s.
  There should be no hitch when the push fires (`push … failed` shows in the
  log only on error).
- **Depends on / touches:** `sync.py` (also 18).

### 3. Leave Now Playing when an episode ends by itself · S
- **Now:** mpv starts with `--idle` (`mpv.py` L314). At end of file its
  window closes but the process lives. `/play/position` checks only
  `is_alive()` (`routers/play.py` L82-87), so the poll in `main.js`
  L2216-2225 never leaves.
- **Change:** with 6, `/play/position` returns `ended: true` once the
  watcher sees eof/idle. The poll treats `!playing || ended` the same:
  `stopPlayPoll()`, `nowPlaying = null`, `navBack()` (no extra save: the
  watcher already saved). Without 6, the fallback is to read `idle-active`
  in `/play/position`.
- **Edge cases:** a file that fails to load: mpv goes idle without ever
  playing. Require `seenPlaying` (already there), and show "Couldn't play
  this file" instead of silently leaving.
- **Tests:** browser (faked): `/play/position` sequence playing → `ended`
  makes the screen navigate back, with focus restored. Backend: the watcher
  sets `ended` on an eof event.
- **User check:** play a short file (or seek to the last 20 s). When it ends,
  the app returns to the episode list on its own, and the episode is ticked
  as watched.
- **Depends on / touches:** 6. `main.js` Now Playing.

### 8. Clean shutdown on every path · M
- **Now:**
  - The window's X: `CloseRequested` → `stop_backend` (`lib.rs` L252, L59-67)
    = `child.kill()` (TerminateProcess). No save, no sync; mpv is orphaned.
  - The lifespan `finally` (`main.py` L155-159: `pusher.flush`, `mpv.stop`)
    never runs.
  - `install_update` (L34) uses the same kill.
  - Downloads cancelled by a kill stay `downloading`, and their dedupe
    (`downloads.py` L87-98) blocks re-downloading forever.
  - `DownloadManager.close` cancels tasks, but `CancelledError` isn't caught
    by `except Exception` (L258), so rows stay `downloading` even on a clean
    exit.
- **Change:**
  - **(a) The X button:**
    - In `CloseRequested { api, .. }`: `api.prevent_close()`, then
      `app.get_webview_window(label).eval("window.__quitFromShell && window.__quitFromShell()")`.
    - A `Mutex<bool>` `closing` flag: a second close request means
      `stop_backend` + `app.exit(0)` straight away.
    - Frontend: `window.__quitFromShell = () => exitAndSync({ ask: false, reason: "close" })`.
    - `routers/sync.py` L39 accepts `close`.
  - **(b) Graceful backend stop:**
    - New `POST /shutdown` (loopback; the origin middleware applies) sets
      `app.state.server.should_exit = True`.
    - `server.py` L53: `uvicorn.run` → `server = uvicorn.Server(uvicorn.Config(...))`,
      `app.state.server = server`, `server.run()`.
    - `stop_backend`: a raw `TcpStream` `POST /shutdown HTTP/1.1` (no new
      crate), poll `child.try_wait()` for up to 5 s, then `kill()`. Log which
      path was taken (`stopped backend (graceful)` / `(killed)`).
  - **(c)** `install_update` gets the same graceful stop, so the lifespan
    stops mpv (covers v0.2.5 review §1.5).
  - **(d) Stuck downloads:**
    - Lifespan startup: `UPDATE downloads SET status='failed', error='Stopped when the app closed' WHERE status IN ('queued','downloading')`.
    - In `_download`: `except asyncio.CancelledError`: mark failed with that
      error, then re-raise.
  - **(e) The quit warning:** `exitAndSync` fetches `/downloads`. With N
    active, the confirm reads "N download(s) in progress will stop. Quit Home
    Media?".
- **Edge cases:**
  - A reused backend (not ours): no `/shutdown`.
  - The backend hung: the 5 s kill fallback.
  - The X pressed while the quit sync runs: the second close exits at once.
  - The frontend not loaded yet (`__quitFromShell` missing): the eval no-ops,
    so the second close exits; or fall back after 3 s with a Rust timer.
  - **A download is running (decided):** the X asks first, with the same
    "N download(s) in progress will stop. Quit Home Media?" prompt; with no
    active download it closes without asking.
- **Tests:**
  - Backend: `POST /shutdown` sets `should_exit`; the startup reset turns
    `downloading`/`queued` into `failed` with the error (DB fixture); a
    cancelled `_download` marks failed.
  - Browser: `smoke_quit.py` gains a `__quitFromShell` case (no confirm,
    same call order) and the active-download warning text.
  - Rust: `cargo check`.
- **User check:**
  - Close with the X during playback: `shell.log` shows `quit requested` and
    `stopped backend (graceful)`; `backend.log` shows `sync (close): …` and
    `backend stopped`; no `mpv.exe` is left in Task Manager.
  - Start a download, then quit: the confirm warns. After the next launch, it
    is in Failed with the reason.
- **Depends on / touches:** 18 and 16. Files: `lib.rs`, `server.py`,
  `main.py`, `routers/sync.py`, `main.js` (`exitAndSync`), `downloads.py`.

### 18. One sync at a time · S
- **Now:** `sync_all_cloud` (`sync.py` L567) can run from `/sync`
  (`routers/sync.py` L37), the 5-minute loop (`main.py` L69) and the quit
  sync, all at once. Only per-title locks exist.
- **Change:** a module-level `threading.Lock` in `sync.py` and
  `run_full_sync(backend, db_path, wait: bool, timeout=20)`:
  - quit/close: wait;
  - Sync now: `wait=False` → `{"error": "already syncing"}`;
  - the loop: `wait=False` → skip the tick (log at DEBUG).
- **Edge cases:** a quit while a loop sync runs waits up to the frontend's
  15 s cap, then quits anyway (same as today).
- **Tests:** two threads calling `run_full_sync` run `sync_all_cloud` once;
  `wait=False` returns busy.
- **User check:** press Sync now twice quickly: the second says "already
  syncing".
- **Depends on / touches:** `sync.py`, `routers/sync.py`, `main.py`.

### 7. Downloads get a season · M
- **Now:**
  - The `downloads` table has `type` and `episode`, no `season` (`db.py`
    L76-90).
  - Dedupe (`downloads.py` L87-98), `_ids_for` (L162), `remove_for_episode`
    (L189), `local_file_for` (`library.py` L194), `build_library`'s
    per-episode watch match (L150-160) and
    `DELETE /library/{id}/episodes/{ep}` (`routers/collection.py` L36) all
    key on the episode only.
  - The frontend: `pickSourceDownload` sends no season (`main.js`
    L2096-2108); `findDownload` (L2119) ignores it; `playLocal` hardcodes
    season 1 for TV (L867).
- **Change:**
  - **Migration:** add `season INTEGER` (and `error TEXT` for 16) with
    `PRAGMA table_info` checks.
  - **Backfill:** TV rows get `season` parsed from `file_path`
    (`S(\d+)E(\d+)`); unparsed rows stay NULL. This rewrites rows, so back up
    the DB first, the same way as `_backup_before_type_migration`
    (`db.py` L241).
  - **Thread `season` through:**
    - `DownloadRequest`, `DownloadManager.start/_ids_for/remove_for_episode`;
    - a new route `DELETE /library/{id}/seasons/{s}/episodes/{ep}` (the old
      one stays for NULL-season rows);
    - `local_file_for` (`season = ?`, falling back to `season IS NULL` only
      when unambiguous);
    - `build_library` (episodes carry `season`, matched by
      `(season, episode)`);
    - `main.js`: `pickSourceDownload`, `findDownload`, `playLocal` (use
      `ep.season`), `removeFromLibrary`, and the library title page labels
      ("S1 E3").
- **Edge cases:** legacy NULL-season rows: playable, listed as "Season ?",
  and removable via the old route. Movies keep `season` NULL.
- **Tests:** S1E1 and S2E1 download independently (no dedupe hit); each
  plays its own file; deleting S2E1 keeps S1E1; the backfill parses
  `Show.S02E05.mkv`; the backup exists before the backfill; build_library
  matches progress per season.
- **User check:** download S1E1 and S2E1 of one show. Both appear in the
  Library under their own seasons, and each plays the right file.
- **Depends on / touches:** 15, 16 and 20 (same files: `downloads.py`,
  `db.py`), plus `library.py`, `routers/collection.py`, `routers/downloads.py`
  and `main.js`.

### 15. Download file names can't collide · S
- **Now:** `dest = dest_dir / _safe_name(filename)`, the leaf name only
  (`downloads.py` L199-205, L214). An existing file is resumed with `Range`
  from its size (L215-218): a different download with the same leaf name
  appends into it.
- **Change:**
  - **Names:** a deterministic path per title and episode:
    - movies: `<Title> (<year>)/<Title> (<year>).<ext>`;
    - TV: `<Title>/Season NN/<Title> SNNEMM.<ext>`.
    - The title and year come from the `titles` row; Windows-illegal
      characters are stripped.
  - **Resume only when** a previous `failed` row for the same
    (title, type, season, episode) **has the same `hash`** and
    `file_path == dest`. Otherwise start fresh (`wb`).
  - Existing files keep their stored `file_path`; nothing is renamed.
- **Edge cases:** two different sources for the same episode → no resume
  (different hash); a very long title (truncate to 100 chars); `titles` row
  missing → fall back to `<hash[:8]>-<leaf>`.
- **Tests:**
  - Two downloads with the same torrent leaf name for different titles →
    two files, both complete and correct.
  - A retry of the same hash resumes (`Range` header sent).
  - A different hash for the same episode doesn't resume.
- **User check:** the downloads folder shows per-show/season folders; files
  play.
- **Depends on / touches:** 7 (season in the path).

### 20. Lighter download progress writes · S
- **Now:** `_download`'s loop (`downloads.py` L242-252) calls `_db_update`
  (open + UPDATE + COMMIT, L56-66) for every 64 KB chunk, plus a sync
  `f.write`, all on the event loop.
- **Change:**
  - Keep `self._progress[dl_id]` in memory, like `_speeds`.
  - `list()` (L124) overlays it.
  - Persist progress at most once a second or per 1% step, and always at the
    end/failure.
  - Use `aiter_bytes(1 << 20)`, and `await asyncio.to_thread(f.write, chunk)`.
- **Edge cases:** a crash mid-download loses up to 1 s of the progress
  figure only (the file on disk is the truth for resume).
- **Tests:** a fake 50 MB stream: `_db_update` is called ≤ a few dozen
  times, not hundreds; the final status is `done` with progress 1.0; `list()`
  shows the in-memory progress mid-download.
- **User check:** while a large download runs, the UI stays responsive.
  Compare speed against v0.2.6 with the measuring script's "downloading"
  scenario.
- **Depends on / touches:** `downloads.py` (with 7, 15, 16).

### 16. Failed downloads say why · S
- **Now:** `except Exception` sets `status='failed'` with no reason
  (`downloads.py` L258-260); the Failed list shows only "Failed" (`main.js`
  L1019).
- **Change:**
  - The `error TEXT` column comes in the item 7 migration.
  - `_download` maps:
    - `httpx.HTTPStatusError` → "HTTP 403 from the download server";
    - `OSError` ENOSPC → "Disk full";
    - other `OSError` → "Couldn't write the file: …";
    - `httpx` timeouts → "Connection timed out";
    - `CancelledError` → "Stopped when the app closed";
    - `cancel()` → "Cancelled".
  - Log a warning with the id and reason.
  - The Failed list shows the reason under the name (`main.js` ~L1015-1020).
- **Edge cases:** long exception text: cap at 200 chars.
- **Tests:** each failure class stores its message; `/downloads` returns
  `error`; browser (faked): the Failed row shows it.
- **User check:** cancel a download → the Failed list shows "Cancelled".
- **Depends on / touches:** 7 (migration), 8 (the startup reset text).

## Round 2, part A: settings, source list, one-click Play

**Order of work:** 21 → 12 → 14 → 9 → 2 → 13 → 1.
- 21 first, so every later UI change runs under the automated browser tests.
- 12 next, so the Play button setting (1) lands in the new Settings layout.
- 14 → 13 → 1 all rebuild the source list (`openSourcePickerLoading`,
  `fillSourceList`, `pickSource` in `desktop/src/main.js`). Doing them in
  that order means focus handling exists before the row spinner, and the
  shared "reporter" from 13 exists before one-click Play reuses it.
- 9 lands before 2, because a cache hit re-runs `check_cached`, which must
  already honour the expiry.

**Shared files:** `desktop/src/main.js` (all items), `desktop/src/styles.css`,
`backend/app/routers/sources.py` (2), `backend/app/torbox.py` + `db.py` (9),
`backend/app/routers/settings.py` (1), `scripts/build-test.bat` (21).

**Riskiest:**
- 12's keyboard model. Settings has to take over its own arrow keys from
  the global row/column focus map without fighting the MutationObserver
  rebuild (`main.js` L3117).
- 2's shared in-flight scrape, which must survive an aborted request
  without ever filling the wrong picker.

### 21. Run the browser tests in build-test.bat · S–M
- **Now:** `scripts/build-test.bat` runs only the backend tests (`[2/6]`,
  `pytest tests -q`). The two browser tests are run by hand:
  - `desktop/tests/smoke_quit.py` is fully faked and hardcodes
    `http://127.0.0.1:5173` (L25);
  - `smoke_context_menu.py` needs a real dev backend and refuses to run
    without `--dev-backend` (L114).
- **Change:**
  - New `desktop/tests/run_all.py`:
    - serves `desktop/src` with `http.server` in a thread on a free port;
    - runs every `smoke_*.py` as a subprocess with `HM_FRONTEND=<url>` in its
      environment;
    - prints a pass/fail summary and exits non-zero if any test fails.
  - Tests read `HM_FRONTEND` (default: the 5173 URL), so the manual way of
    running them still works.
  - A test that needs a real backend sets `REQUIRES_DEV_BACKEND = True`, and
    `run_all` skips it with a note.
  - Convert `smoke_context_menu.py` to fakes in this round: item 1 adds
    "Choose source…" to the menus it covers, so it must run in the build. Its
    `/watch/*` writes go to an in-memory fake that the checks assert on.
    Backend behaviour stays covered by pytest.
  - `build-test.bat`: a new step `[3/7] Browser tests`, after the backend
    tests:
    - check `"%PY%" -c "import playwright"`; if it's missing, print the
      one-time install (`"%PY%" -m pip install playwright` then
      `"%PY%" -m playwright install chromium`) and fail;
    - run `"%PY%" "%WT%\desktop\tests\run_all.py"`;
    - `set SKIP_BROWSER_TESTS=1` skips the step (an escape hatch, announced
      in the log).
- **Edge cases:**
  - Port 5173 may be busy: `run_all` picks a free port.
  - A test hanging on a missed selector: a per-test timeout (120 s) kills it
    and counts it as a failure.
- **Tests:** `run_all.py` against a deliberately failing dummy test exits
  non-zero (check once by hand, then remove the dummy).
- **User check:** `scripts\build-test.bat <branch>` shows "Browser tests:
  N passed", and the build stops on a failing one.
- **Depends on / touches:** every later UI item adds its `smoke_*.py` here.

### 12. Settings revamp into categories · M
- **Now:**
  - `renderSettings` (`main.js` L2466) writes 7 equal `<section
    class="trakt-panel">` boxes in one grid: `playback-panel`,
    `trakt-panel`, `sync-panel`, `tmdb-panel`, `torbox-panel`,
    `cache-panel`, `updates-panel`.
  - It then awaits all 7 loaders at once (L2487). `loadCacheStatus` →
    `/config` walks the whole poster folder (`routers/config.py` L51).
  - Deep links: `openSettingsFor(panelId)` (L467) scrolls to and highlights
    a panel. The top-bar dots link to `m.panel || key + "-panel"` (L419),
    and the update dot to `updates-panel` (L431).
  - Keys go through the global focus map (`buildFocusMap` L2324, handler
    L3039).
- **Change:**
  - **Registry** `SETTINGS` in `main.js`, a list of categories, each with
    sections `{id, title, load}`:
    - `playback`: `playback-panel` (fullscreen mode), `playbutton-panel`
      (item 1);
    - `language`: filled by item 4;
    - `accounts`: `torbox-panel`, `tmdb-panel`, `sync-panel` (titled "Google
      Drive"), `trakt-panel`;
    - `storage`: `cache-panel`, plus a new `downloads-panel` (folder from
      `/config` `download_dir`, space used);
    - `about`: `updates-panel`, plus a new `logs-panel` with "Open logs
      folder".
  - **Logs folder:** `/config` returns `log_dir`. Open it with
    `tauriInvoke("open_url", {url: dir})`; `open::that` opens paths too.
  - **Navigation:** `navPush("settings", {cat})`. `renderSettings(params)`
    renders the rail plus only that category's section shells, then runs only
    those loaders. The existing loaders already no-op when their panel is
    absent (e.g. L2502), so they work unchanged.
  - **Last category:** remembered in a module variable for the session.
  - **Deep links:** `openSettingsFor(panelId)` looks up the category that
    contains the section, then navigates and highlights as today.
  - **Problem dots:** a `CAT_SVC` map sends `svcStatus` keys to categories
    (tmdb, torbox, trakt, drive → accounts; an available update → about).
    `renderServiceStatus` also paints `.set-cat .flag`.
  - **Keyboard:**
    - `focusables()` (L2318) returns `[]` while `.settings` is mounted, so
      the global map and the MutationObserver leave it alone.
    - A keydown handler on the settings root uses real DOM focus and calls
      `stopPropagation` on nav keys.
    - Rail: Up/Down move focus and switch the category straight away;
      Right/Enter go to the first control in the pane.
    - Pane: Up/Down step through controls in DOM order; Left returns to the
      rail. Inside a text input, Left/Right edit the text.
    - Backspace: from the pane to the rail; from the rail, `navBack()`.
  - **CSS:** a two-column grid (rail ~200px + pane). At ≤640px the rail
    becomes a row of tabs.
- **Edge cases:**
  - The Trakt-dot dismiss calls `loadTraktStatus` (L464); that's fine when
    the panel is absent.
  - A loader still in flight when the category changes must not write into
    the new pane. Each loader looks its panel up by id, so it does nothing
    once the panel is gone.
- **Tests:** `smoke_settings.py` (faked API, counting requests per route):
  - only the open category's routes are called;
  - Up/Down on the rail switches category;
  - a top-bar dot's "Open Settings" lands on Accounts with `sync-panel`
    highlighted;
  - Backspace goes pane → rail → previous screen;
  - a bad `/tmdb/status` puts a dot on Accounts.
- **User check:** with the keyboard or remote only, walk through every
  category; change the fullscreen mode; open Settings from a top-bar dot.
- **Depends on / touches:** item 1 adds `playbutton-panel`; item 4 fills
  Language.

### 14. Keyboard focus in the source list (bug) · S
- **Now:**
  - The overlay (`openSourcePickerLoading` L1935) never moves DOM focus.
    `.src-row` (L1998) is a plain div, and `setFocus` only calls `focus()` on
    inputs (L2393).
  - The detail action row's handler (L1488) and the episode grid's
    (L1229) call `stopPropagation` on arrows/Enter. So with the list open,
    keys reach the Play button or episode card underneath, and the global
    overlay-aware handler never sees them.
  - Escape/Backspace close paths (L3085, `goBack` L2447) reset the button
    to "Play", not `playLabelFor` (L886).
- **Change:**
  - In `openSourcePickerLoading`, remember `opener = document.activeElement`
    and focus Cancel. `fillSourceList` gives rows `tabIndex = 0` and focuses
    the first row, unless the user has already moved.
  - One keydown handler on the overlay calls `stopPropagation` on nav keys:
    - Up/Down step through a linear list: Play/DL toggle (one stop;
      Left/Right switch it), rows, Cancel;
    - Enter activates;
    - Escape/Backspace call `handles.dismiss()`.
  - `dismiss()` is the only close path, and the global Escape and `goBack`
    branches call `overlay._dismiss`. It restores the label with
    `playLabelFor` and focuses `opener` if it's still connected.
  - `focusables()` returns `[]` while the overlay is open.
  - CSS: `.src-row:focus` looks like `.src-row.focused`.
- **Edge cases:**
  - The list fills while the user is on Cancel: don't steal focus.
  - Mouse clicks still work.
  - `ctxKeyTarget` already ignores Enter while an overlay is open (L1788).
- **Tests:** `smoke_picker_keys.py`, keyboard only:
  - open from the Play button: ArrowDown + Enter resolves the 2nd row's hash;
  - Escape closes the list and the Play button has focus again;
  - open from an episode card: Escape returns focus to that card;
  - while the list is open, Enter never triggers a second `/sources/{id}`.
- **User check:** on the HTPC remote/keyboard, open the list, move, pick,
  and back out.
- **Depends on / touches:** the base for 13 and 1.

### 9. Torbox "not cached" expires · S
- **Now:** `TorboxClient.check_cached` (`backend/app/torbox.py` L270)
  returns the stored `debrid_state.cached` whenever a row exists. A 0 is
  trusted forever.
  - `_state_upsert` (L243) never refreshes `added_at` on conflict, and there
    is no "checked at" field.
- **Change:**
  - `db.py` gets an idempotent migration: `ALTER TABLE debrid_state ADD
    COLUMN checked_at TEXT`, when `PRAGMA table_info` lacks it.
  - `_state_upsert` sets `checked_at = datetime('now')` on insert and on
    update.
  - `check_cached`:
    - `cached=1` → True (unchanged);
    - `cached=0` checked within `NOT_CACHED_TTL_H = 6` → False;
    - otherwise ask Torbox again (a NULL `checked_at` counts as stale).
- **Edge cases:** a Torbox error during a re-check keeps the old 0 and
  doesn't update `checked_at`, so it's retried next time.
- **Tests:** pytest with a fake `_get` that counts calls:
  - a stale 0 re-checks;
  - a fresh 0 doesn't;
  - a 1 never does;
  - a legacy NULL re-checks;
  - the migration runs twice without error.
- **User check:** none visible. A source that was "not cached" earlier
  shows Cached once Torbox has it.
- **Depends on / touches:** item 2's cache hits re-run it.

### 2. Cache scraped sources for 30 minutes, strictly per title · M
- **Now:**
  - `POST /sources/{tmdb_id}` (`routers/sources.py` L44) scrapes every time.
  - Frontend `sourceCache` (`main.js` L184) has no expiry and holds 24
    entries. Its key `srcKey` (L187) is `src:<id>` for movies and
    `src:<id>:<s>:<e>` for TV, with no type.
  - Only `prefetchSources` fills it (L214). An abort by
    `abortStalePrefetch` (L221) caches nothing.
  - The Play path's own fetch (L2141-2148) never stores its result.
- **Change (backend):**
  - New `app/source_cache.py`, `SourceCache`:
    - key `(tmdb_id, type, season, episode)`, built from the *resolved*
      type (`details.media_type`); movies always use season/episode =
      None;
    - TTL 1800 s, at most 64 entries (LRU);
    - only non-empty scrape results are stored, without the Torbox flags.
  - `get_or_scrape(key, factory)` keeps one shared `asyncio.Task` per key.
    The handler awaits `asyncio.shield(task)`: a request aborted by the
    frontend still finishes and fills the cache, and a Play arriving
    mid-prefetch waits on the same scrape instead of starting another.
  - `SourceQuery` gets `refresh: bool = False`, which bypasses and replaces
    the entry.
  - The Torbox `cached` flags are recomputed on every response through
    `check_cached`, so item 9's expiry applies.
  - The response adds `key: {tmdb_id, type, season, episode}`,
    `from_cache`, and `age_s`.
- **Change (frontend):**
  - `srcKey(d, s, e)` becomes `src:<type>:<id>:<s|->:<e|->`.
  - Cache entries carry `expiresAt` (30 min) and are evicted on read when
    stale.
  - The Play path stores its result through `rememberSources`.
  - Before filling the open list, `startPlayback` checks that the response's
    `key` equals the key being shown (`d.id`, `d._type`, the selected
    season/episode at that moment). On a mismatch it drops the response
    and refetches.
  - The picker gets a Refresh button (`refresh: true`).
- **Edge cases:**
  - **Never serve one title's sources for another.** Type is in every key
    (movie and show share ids: tv 79744 vs movie 79744). There is no
    "last opened" slot. The key echo is checked before the list is filled.
  - The episode changes while a fetch is in flight: the late result is
    cached under its own key and never fills the open list.
  - A failed or empty scrape isn't cached.
  - A request without `media_type` resolves the type before building the
    key.
- **Tests:**
  - pytest (fake `scrape` counting calls, fake TMDB):
    - movie 79744 and tv 79744 get separate entries;
    - S1E1 ≠ S1E2;
    - a second request within the TTL doesn't scrape;
    - after the TTL (monkeypatched clock) it scrapes again;
    - `refresh` re-scrapes;
    - two concurrent requests trigger one scrape;
    - a cancelled request still fills the cache;
    - empty results aren't cached;
    - the response echoes its key.
  - Browser test (`smoke_source_cache.py`): open X → Y → X, and each list
    shows its own fake sources, with the third open making no new
    `/sources` call. A response with a mismatched key is never shown.
- **User check:** open an episode, wait for sources, back out and reopen:
  the list is instant. Then open a different episode or title and check its
  list differs.
- **Depends on / touches:** 9 (flags); 1 (reads the cache).

### 13. Show progress while a source starts playing · S–M
- **Now:**
  - `pickSource` (L2043) awaits `/sources/resolve` (Torbox add + poll, up to
    ~15 s), then `savedStartSeconds`, then `/play`, with no feedback.
  - Failures use `alert()` (L2054, L2067).
  - `pickSourceDownload` (L2075) behaves the same way.
  - Rows stay clickable meanwhile (L2014), so a double click starts two
    resolves.
- **Change:**
  - Refactor to `pickSource(d, source, season, episode, mode, reporter,
    signal)` returning `{ok, error}`. `reporter` has `step(text)`,
    `fail(reason)` and `done()`.
  - **Row reporter:** adds `.src-row.busy` with the existing `.spinner`
    (`styles.css` L595) and a `.src-status` line. The other rows get
    `.disabled`, which ignores clicks and Enter.
    - Steps: "Getting the stream from Torbox…" → "Starting the player…".
    - `fail` shows an inline `.src-error` with `resolved.error` or the
      exception message, and re-enables the rows.
  - **Cancel:** an `AbortController` per attempt. Escape/Back during the
    Torbox step aborts the attempt and ignores a late result (token check).
    Once "Starting the player…" begins there's no cancel, so a late `/play`
    can't open mpv behind a closed list.
  - **Download:** "Adding to downloads…", with the same inline errors.
- **Edge cases:**
  - Two quick picks: the first sets the rows disabled before its first
    `await`.
  - The list is closed mid-resolve: the reporter is detached and does
    nothing.
- **Tests:** `smoke_play_feedback.py`, with `/sources/resolve` faked to take
  1.5 s:
  - `.busy` row, spinner and the Torbox text are shown;
  - a second row's click makes no extra resolve;
  - a fake failure shows the inline error, no dialog (`page.on("dialog")`
    fails the test), and the rows come back;
  - Escape mid-resolve makes no `/play` call afterwards.
- **User check:** pick a source not in your Torbox account: you see the
  steps. Pick a broken one: you see the reason inline.
- **Depends on / touches:** on top of 14; its reporter is reused by 1.

### 1. One-click Play and the Play button setting · M
- **Now:**
  - Every Play entry point calls `startPlayback(d, btn, seasonSel,
    episodeSel)` (L2126), which always opens the list:
    - detail Play button L1414;
    - episode card click L1321;
    - episode grid Enter L1240;
    - episode menu "Play E n" L1201;
    - poster/Continue Watching "Play" via detail autoplay L1867/L1879.
  - The button is labelled "Play/DL" (L889), and DL is a toggle inside the
    list (L1956).
- **Change:**
  - **Settings keys,** in `_WHITELIST` in `backend/app/routers/settings.py`
    (L22-34), validated like `playback_mode` (L130), with defaults in
    `view()`:
    - `play_button` ∈ {`top`, `list`}, default `top`;
    - `play_fallback` ∈ {`list`, `next`}, default `list`.
  - **Frontend:** a `playPrefs` value loaded at startup and refreshed when
    the Playback section saves. `startPlayback` branches:
    - `list`: today's behaviour.
    - `top`:
      - get sources (cache/in-flight, item 2);
      - none → open the list with "No sources found";
      - otherwise show a small `.play-status` overlay on the detail page
        (reporter from 13) and try `sources[0]`;
      - on failure with `list` → open the list with that row's inline error;
      - on failure with `next` → try `[1]`, `[2]` ("Trying source 2 of
        3…", `MAX_AUTO_TRIES = 3`), then open the list showing each
        error.
  - **Labels and entry points:**
    - the detail button says "Play" (+ episode label);
    - a "Sources" button next to it opens the list, including Play/DL;
    - "Choose source…" in the episode menu and the poster menus; from
      a poster it navigates with `{autoplay: false, pick: true}`.
  - **Settings UI:** `playbutton-panel` in Playback, with mode buttons like
    `renderPlaybackPanel` (L2509). The "If it fails" choice shows only for
    `top`.
- **Edge cases:**
  - A movie or show whose source list is still being scraped: Play waits
    on the in-flight scrape, with "Finding sources…" in the status overlay.
  - Esc in the status overlay cancels (as in 13).
  - A local downloaded file still plays through `playLocal` (L865),
    unchanged.
- **Tests:**
  - pytest: invalid `play_button`/`play_fallback` → 400; the defaults appear
    in `GET /settings`.
  - `smoke_one_click.py` (fakes):
    - defaults: Play resolves `sources[0].hash` with no list;
    - a fake failure opens the list with row 1's error;
    - with `play_fallback=next`, resolve runs for hashes 0, 1, 2, then the
      list opens;
    - with `play_button=list`, the list opens straight away;
    - "Choose source…" opens the list.
- **User check:**
  - Play an episode: it starts with one press.
  - Set "If it fails" to "Try the next source", pick a title with a broken
    top source, and watch it move on.
  - "Choose source…" still offers Download.
- **Depends on / touches:** 12 (panel), 2 (cache), 13 (reporter), 14
  (list focus). Extends `smoke_context_menu.py` (menu items).

### 24. Update bubble at startup · S (added 2026-12-07)
- **Now:** `checkForUpdateOnStartup` (`main.js` L437-443) sets
  `updateAvailable = (update === true)`, but the shell's `check_for_update`
  returns `Option<UpdateInfo>` (`{version, notes}` or null), so the bubble
  never shows. The Settings button's `checkForUpdate` (L2571) handles the
  result correctly, which is why updating from Settings works (0.2.5 → 0.2.6
  confirmed on the HTPC). Errors are swallowed. The bubble is styled blue
  (`.svc-dot-update`, `styles.css` L627).
- **Change:**
  - `updateAvailable` holds the update object or null; the tip says
    "Home Media <version> is ready to install" with "Open Settings".
  - **Amber**, as the user asked (the problem dots are amber too; the tip
    text tells them apart).
  - Re-check every 12 hours, so a PC left on for days still learns about a
    release (one HTTPS request each time).
  - A failed check is logged with `console.warn`.
- **Edge cases:** offline → no bubble, a warning. The fix only takes effect
  from the version that ships it: 0.2.6 won't announce 0.3.0 (install it
  from Settings).
- **Tests:** browser (faked, Tauri stub): `{version: "9.9.9"}` → an amber
  dot whose tip names 9.9.9; null → no dot; a rejected invoke → no dot and a
  warning; the 12 h timer re-checks (fake timers or a shortened interval).
- **User check:** none until a release after 0.3.0 exists; then the bubble
  appears at startup.
- **Depends on / touches:** 12 (renderServiceStatus also paints the rail's
  problem dots).

## Round 2, part B, and round 3

**Order of work**
- 19 (airing-show cache) lands with or before 5 (air dates). Both read the same cached season/details payloads, and "Airs …" labels are only right once airing shows refresh twice a day.
- 4 (languages) comes after 12 (Settings registry, round 2A): its settings live in the new Language category. It also needs `/play` to know which title is playing, which round 1's backend progress tracking (6) adds as well. Share one `PlayRequest` change between them.
- Round 3:
  - 10 (Home load) comes after 19. 19 makes airing shows go cold every 12 h instead of every 7 days, so cold Continue Watching loads become more common and 10 matters more.
  - 22 (sync hidden titles) is independent.
  - 11 (HDR) is a test pass on the HTPC.
  - 23 is the final release gate.

**Shared files**
- `backend/app/routers/play.py` + `backend/app/mpv.py`: 4, 6 (round 1), 11.
- `backend/app/tmdb.py`: 19, 10.
- `backend/app/routers/library.py`: 10, 22.
- `backend/app/sync.py`: 22, plus round 1's 17/18.
- `desktop/src/main.js` episode grid (~L1301): 5, 14.
- The Settings registry: 4, 11.

**Riskiest parts**
- **4:** mpv's automatic track choice depends on how releases tag their tracks. An option set for one title must not carry over to the next.
- **22:** a sync doc change that older clients must tolerate.

---

### 4. Audio and subtitle languages · M
- **Now:**
  - mpv gets no language options. `BASE_ARGS` (`backend/app/mpv.py` L90-93) is only `--hwdec=auto-safe --fs`, and `launch_args()` (L312-324) adds `--idle`, the IPC pipe, the playback mode and `--screen`.
  - `/play` has no idea which title is playing. `PlayRequest` (`backend/app/routers/play.py` L25-28) carries only `url`, `file_path` and `start_seconds`. `MpvClient.play()` (`mpv.py` L378-380) sends `loadfile <target> replace`.
  - Nothing reads TMDB's `original_language`, though the details payload `title_typed()` returns (`backend/app/tmdb.py` L303-308, cached 7 days) already contains it.
  - The frontend calls `/play` from `pickSource` (`desktop/src/main.js` ~L2059) and `playLocal` (~L870), with no title fields.
- **Change:**
  - **Settings keys** (`backend/app/routers/settings.py` `_WHITELIST` L22-34, validated in `update()` L118-135 like `playback_mode`):
    - `audio_lang`: ISO 639-1 from a short allowed list (en, es, fr, de, it, pt, ja, ko, zh, …), default `en`;
    - `sub_lang`: same list, default `en`;
    - `prefer_original_audio`: `"1"`/`""`, default `"1"`.

    The GET view reports the defaults when a key is unset.
  - **`PlayRequest` gains optional `title_id`, `type`, `season`, `episode`.** Optional so an older frontend still plays. Agree the exact shape with 6, which needs the same fields.
  - **New `playback_languages(db_path, client, title_id, type)` helper in `play.py`:**
    - **Audio:** `alang` = `[original, audio_lang]` when `prefer_original_audio` is on and TMDB's `original_language` isn't `audio_lang`; otherwise `[audio_lang]`.
    - **Subtitles:** `slang` = `[sub_lang]`.
    - **TMDB quirks:** `xx` (no language) or missing → just `audio_lang`. `cn` is TMDB's Cantonese code → map to `zh` (plus `yue`). mpv treats 2- and 3-letter ISO codes as equivalent and matches IETF tags, so no further mapping table is needed (confirm in the pinned build).
    - **Never blocks playback:** if the TMDB lookup fails or there's no key, fall back to `[audio_lang]`. Offline local files work the same way.
  - **Every `/play` sets `alang` and `slang` over IPC before `loadfile`** (`set_property alang "ja,en"`), English titles included, so a Korean title's settings never carry over to the next one. Runtime option changes apply to the next file loaded, which avoids `loadfile`'s per-file options argument: its position changed in mpv 0.38 (an index argument was inserted).
  - **Fixed at launch, in `BASE_ARGS`:** `--subs-with-matching-audio=forced` (no subtitles when the audio is already in your subtitle language, except forced "signs" tracks) and `--subs-fallback=no` (don't fall back to a default-flagged subtitle in another language).
  - **Frontend:** `pickSource` / `playLocal` / one-click Play (1) send `title_id: d.id, type: d._type, season, episode`.
  - **Settings → Language** section (registry from 12): Audio language, Subtitle language, "Prefer original audio for non-English titles", and the note "Applies from the next video you play."
- **Edge cases:**
  - **Dub-only release:** no original track, so English plays. With `subs-with-matching-audio=forced`, subtitles stay off, which is correct.
  - **Untagged tracks** (`und`): mpv falls back to the file's default-flagged track.
  - **`--subs-fallback=no`:** a foreign film with only Spanish subtitles shows none. That's intended: subtitles are wanted only in `sub_lang`.
  - **`playLocal`** sends `season: 1` hardcoded for TV (`main.js` L867). Round 1's download seasons (7) fixes that; don't copy it.
  - **Option values to confirm in the pinned build** (shinchiro 2026-11-11, `.github/workflows/release.yml` L73): `subs-with-matching-audio` default `yes`, values `yes|forced|no`; `subs-fallback` `yes|default|no`. Also check that `set_property alang` accepts a comma string; else send a list.
- **Tests:**
  - **pytest `test_play_languages.py`** (fake mpv client records commands, fake TMDB client), each failing before:
    - English title → `alang=en`;
    - `original_language=ja` → `alang=ja,en`;
    - `ko` with the setting off → `en`;
    - `cn` → `zh,…`;
    - `xx`/missing → `en`;
    - TMDB raises → `en` and play still succeeds;
    - two plays in a row (ko then en) → the second sets `en`;
    - a request without `title_id` (old frontend) → `en`.
  - **pytest:** `launch_args()` contains `--subs-with-matching-audio=forced` and `--subs-fallback=no`.
  - **pytest:** settings validation rejects unknown languages.
  - **Browser test (faked, like `smoke_quit.py`):** the Language section renders three controls and PUTs the right keys; the `/play` body includes `title_id`/`type`.
- **User check:**
  - an English show plays English audio with no subtitles;
  - an anime with a Japanese track plays Japanese with English subtitles;
  - Squid Game plays Korean with English subtitles;
  - turning the setting off gives English audio on the anime (if it has a dub).

  Use mpv's track list (`F8`/`Tab`, or the OSC) to see what was picked.
- **Depends on / touches:** 12 (registry), 6 (`PlayRequest` fields), 1 (one-click Play sends the same body), 11 (also adds launch options).

### 5. Air dates on episode cards · S
- **Now:**
  - Episode cards are built in the season loader (`desktop/src/main.js` L1300-1336). The body has only `ep-name` (`E{n} · {name}`, L1318) and the overview (L1319).
  - The data comes from `GET /tmdb/season/{id}/{season}` (`backend/app/routers/tmdb.py` L163-171 → `TmdbClient.season_episodes`, `tmdb.py` L329-331, cached 7 days). TMDB's season episodes include `air_date` (`YYYY-MM-DD` or null), which is unused.
- **Change:**
  - In the card loop, add `<div class="ep-date">` after `ep-name`:
    - **Aired:** "May 8, 2025".
    - **Future date:** "Airs Jun 3, 2026".
    - **null:** nothing.
  - Parse `YYYY-MM-DD` as a **local** date (`new Date(y, m-1, d)`, never `new Date("2025-05-08")`, which is UTC midnight and shows May 7 west of UTC).
  - Format with a module-level `Intl.DateTimeFormat("en-US", {month: "short", day: "numeric", year: "numeric"})`, created once.
  - Compare against today's local date to decide "Airs".
  - CSS: muted, ~12px, one line, `.ep-card .ep-date` in `styles.css` next to `.ep-name` (L361).
- **Edge cases:**
  - **Episode airing today:** counts as aired (no "Airs").
  - **Specials (season 0)** often have no dates.
  - **Stale cache:** covered by 19.
- **Tests:** browser test (faked `/tmdb/season` with dates `2001-05-08`, `2099-06-03` and null): card text shows "May 8, 2001", "Airs Jun 3, 2099" and nothing. Also run a case with the browser's time zone forced to `America/Los_Angeles` (Playwright `timezone_id`) to catch the UTC off-by-one.
- **User check:** open a show you're current on (e.g. The Rookie). Past episodes show dates; the next unaired one shows "Airs …".
- **Depends on / touches:** 19; 14 also edits the episode grid area (focus), so merge carefully.

### 19. Shorter TMDB cache for shows still airing · S
- **Now:**
  - Everything detail-like uses `TTL_DETAILS = 7 days` (`tmdb.py` L27): TV details through `_details_with_imdb` (L284), and season payloads (L331).
  - `_fetch()` (L171-204) stores the ttl with the row (`_cache_set`, L156-166), and `_cache_get` (L140-154) honours the stored `ttl_seconds`.
  - `next_aired_episode` (`backend/app/routers/library.py` L22) reads `last_episode_to_air` from those cached details, so up-next can lag a new episode by a week.
- **Change:**
  - `_fetch()` takes an optional `ttl_for: Callable[[dict], int]`. On write it stores `ttl_for(data)`. On read it uses `min(stored_ttl, ttl_for(payload))`, so rows cached for 7 days before the upgrade shorten straight away. No migration is needed.
  - `airing_ttl(details)`: 12 h when `next_episode_to_air` is set, or `status` is in {"Returning Series", "In Production", "Planned", "Pilot"}; else `TTL_DETAILS`.
  - `season_ttl(season)`: 12 h when any episode's `air_date` is null, in the future, or within the last 14 days; else `TTL_DETAILS`.
  - Pass them for `tv/{id}` in `_details_with_imdb` (movies unchanged) and for `tv/{id}/season/{n}` in `season_episodes`.
  - New constant `TTL_AIRING = 12 * 3600` with a comment explaining why.
- **Edge cases:**
  - **The `external_ids` row** keeps 7 days: the IMDb id never changes.
  - **Offline:** an expired row means a failed fetch. Today that raises. Keep that behaviour, but log it; serving stale on error is a possible later improvement.
- **Tests:** pytest with a fake clock / `created_at` written directly:
  - a "Returning Series" payload 13 h old → refetch;
  - an "Ended" payload 13 h old → cache hit;
  - a pre-existing row stored with 7 days but airing → treated as 12 h;
  - a season with a future `air_date` → 12 h;
  - an all-past season → 7 days.
- **User check:** none needed beyond 5; up-next picks up a new episode the same day.
- **Depends on / touches:** 5, 10.

### 10. Faster Home load (measured, cap 4) · S
- **Now:**
  - `watch_list` (`routers/library.py` L59-189) loops over every title with progress and `await`s `client.title_typed()` one at a time (L153-157), plus `next_aired_episode` for caught-up shows.
  - For TV, `_details_with_imdb` (`tmdb.py` L277-288) makes a second request for `external_ids`, because TV details never contain `imdb_id`. A cold TV title is 2 sequential requests.
  - Continue Watching only needs the name, the type and `last_episode_to_air`; never `imdb_id`.
- **Change:**
  - Split `watch_list` into pass 1, which filters rows exactly as today (synchronous, no TMDB), and pass 2, which looks up details with `asyncio.gather` behind `asyncio.Semaphore(4)`. Keep the per-title `try/except` (one failure drops one card). Items are assembled in pass-1 order, then sorted as today.
  - `title_typed(..., need_imdb=False)` skips the `external_ids` fetch for this caller only. That halves the cold requests for TV.
  - One timing log line: `continue watching: N titles, M TMDB fetches, X ms`. `TmdbClient` counts network vs cache hits per call.
- **Measurement (decides whether it stays):**
  - On the dev PC, against a copy of the DB:
    - **cold:** delete the `tv/%`/`movie/%` rows from `tmdb_cache` in the copy;
    - **warm:** run again.
  - Compare old vs new, 3 runs each. Then one cold run on the HTPC.
  - **Keep it only if** the cold load is clearly faster and the warm load isn't slower. The cap of 4 keeps the HTPC from opening a burst of connections.
- **Edge cases:**
  - **Ordering:** unchanged (sorted by `last_watched`).
  - **TMDB rate limit:** about 50 requests/s; 4 at a time is well under it.
  - **SQLite cache reads** stay synchronous on the loop, as today. They're cheap, and the gain is overlapping network time.
- **Tests:** pytest with a fake client that records peak concurrency and per-title delays:
  - peak ≤ 4;
  - output identical to sequential (same items, same order);
  - one title raising drops only that card;
  - `need_imdb=False` makes no `external_ids` call.
- **User check:** Home feels the same or faster on the HTPC after a week-old cache. The log line shows the numbers.
- **Depends on / touches:** 19 (more cold loads), 23 (HTPC numbers).

### 22. Sync "Remove from Continue Watching" · M
- **Now:**
  - `POST /watch/hide` (`routers/library.py` L372-391) upserts `continue_hidden` (`backend/app/db.py` L112-117) with `datetime('now')`, local only: no push is scheduled.
  - `watch_list` hides a title while `last_watched < hidden_at` (`routers/library.py` L88-94, L149-151).
  - Docs: `build_title_doc` (`backend/app/sync.py` L250-309) → `build_doc` (`backend/app/storage.py` L85-102, `DOC_VERSION = 1` at L22, `doc_is_valid` L105-107).
  - `doc_data_ts` (`sync.py` L338-355) covers the title and watch `updated_at` only.
  - `_merge_doc` (L414-533) knows nothing about hiding.
- **Change:**
  - **`build_title_doc`** reads `continue_hidden` for the pair and adds top-level `"hidden_at": "<sqlite-form ts>"` when present, normalised with `normalize_ts` (L238-248).
  - **`doc_data_ts`** includes `hidden_at`, so a hide makes the local doc newer and `sync_all_cloud`'s comparison (L606-607) pushes it.
  - **`_merge_doc`:** when the doc's `hidden_at` is newer than the local one (or there's no local row), upsert `continue_hidden` with the doc's value, stored verbatim (same provenance rule as the watch rows). An older value or a missing key leaves the local row alone. Sync never deletes.
  - **`/watch/hide`** calls `_schedule_push` (L292-298).
  - **Un-hiding needs no new state:** watching again makes `last_watched > hidden_at` on both PCs once the watch row syncs.
  - **Text:** menu label stays; the README line "This is per PC" (`README.md` L51-52) is updated.
- **Compatibility:**
  - **Keep `DOC_VERSION = 1`.** Old clients' `doc_is_valid` would reject a version 2 doc, which would break their whole sync. An optional extra key is ignored by old `_merge_doc`.
  - A 0.2.x client that pushes a newer doc drops `hidden_at` from the remote copy. The local hide on the 0.3.0 PC survives, and in practice an old client only pushes after watching, which un-hides anyway. Both PCs move to 0.3.0 soon.
- **Edge cases:**
  - **Hide, then watch on the other PC before syncing:** the watch is newer, so the title shows. Correct.
  - **Clock skew between PCs:** same last-write-wins risk as today's rows.
- **Tests:** pytest:
  - the doc contains `hidden_at` after a hide;
  - `doc_data_ts` moves forward on a hide;
  - merging a doc with a newer `hidden_at` creates/updates `continue_hidden`;
  - an older `hidden_at` or none → unchanged;
  - an end-to-end two-DB run through `LocalFolderBackend` (hide on A, sync A, sync B → B's `watch_list` hides it; a newer watch on B → both show it);
  - an old-format doc (no key) merges fine;
  - `/watch/hide` schedules a push.
- **User check:** remove a show from Continue Watching on the dev PC, press Sync now, then Sync now on the HTPC: it's gone there too. Watch an episode of it on either PC: it comes back on both.
- **Depends on / touches:** `sync.py` (round 1's 17/18 change nearby code), `library.py`.

### 11. HDR check on the HTPC · S (testing; code only if needed)
- **Now:**
  - No `--vo`, and no HDR or colour options, are passed (`mpv.py` L90-127), so mpv's defaults apply: gpu-next, with the target colorspace hint in `auto` mode.
  - Playback modes: exclusive fullscreen (`--d3d11-exclusive-fs=yes`, L104) and fullscreen window (`--d3d11-flip=no`, L120).
  - A personal `%APPDATA%\mpv\mpv.conf` still applies (review-2026-12-05 §3.3) and could set `vo=gpu`.
- **Procedure** (HTPC, Windows HDR **on**; repeat in both playback modes):
  1. Check for a personal `mpv.conf` on the HTPC and note any `vo`, `target-*` or `tone-mapping` lines.
  2. Play an HDR10 file. Open mpv stats (`i`, then page 1): note the output colorspace/transfer, and whether the TV shows its HDR badge. Check highlights and skin tones.
  3. Play a Dolby Vision profile 5 file (no HDR10 fallback): colours should be correct, not green or purple.
  4. Play an SDR file afterwards: the TV must look normal (no washed-out or stuck HDR).
  5. Note any blank screen or delay switching modes in exclusive fullscreen.
  6. Record the results in `docs/playback-smoothness.md` (new "HDR" section).
- **Change (only if the test shows mpv's tone mapping is worse than the TV's):** Settings → Playback → "Let the TV handle HDR tone mapping" (`hdr_tv_tonemap`, `"1"`/`""`, default off) adds `--target-colorspace-hint-mode=source` at launch. That option exists in mpv builds from July 2025 on; confirm it in the pinned build. It's a launch option, so a changed value must restart mpv, as `ensure_running` (`mpv.py` L287-306) already does for the playback mode. Add the setting to the restart comparison.
- **Tests (if the setting is added):** pytest: `launch_args()` includes the flag only when the setting is on, and toggling it restarts mpv.
- **Depends on / touches:** 12 (Playback category), 4 (also adds launch options).

### 23 (second half). 0.3.0 measurement and release gate
- **When:** on the 0.3.0 release candidate (round 3 build, `scripts\build-test.bat release/v0.3.0`) on the HTPC, after the other round 3 items.
- **How:** rerun the round 1 measuring script (designed with the baseline) with the same scenarios, same titles and same duration as the 0.2.6 baseline:
  - idle on Home;
  - browsing (rows + detail pages);
  - playing an episode (with backend progress tracking now running);
  - downloading.
- **Gate (decided):** not an automatic block. Going over either threshold
  triggers an investigation (which process grew, in which scenario, and
  why) before the release goes ahead:
  - total memory of webview + backend + mpv within +15% of the baseline in every scenario;
  - average CPU within +2 percentage points;
  - no new peaks that stutter playback (no dropped frames in mpv stats).

  Anything over a threshold is explained or fixed before releasing.
- **Record:** a results table next to the baseline in `docs/` (same file), plus a line in STATE.md.

## Decisions on the open questions (user, 2026-12-07)
1. **Closing with the X while a download runs: ask first.** The X skips the
   quit prompt normally, but asks when a download is active (item 8).
2. **Download folders as proposed** (item 15): movies in `Title (Year)/`,
   shows in `Show/Season 01/Show S01E02.mkv`.
3. **A "Sources" button next to Play** on the detail page opens the source
   list (and Download) (item 1).
4. **`smoke_context_menu.py` moves to fakes**; pytest keeps covering the
   backend (item 21).
5. **Playwright + Chromium** on the dev PC (~150 MB, once) is fine (item 21).
6. **Forced subtitles show automatically**:
   `--subs-with-matching-audio=forced` (item 4).
7. **The short language list** (en, es, fr, de, it, pt, ja, ko, zh) (item 4).
8. **The resource thresholds don't block the release outright.** Going over
   +15% memory or +2 points CPU in any scenario triggers an investigation
   (what grew and why) before the release goes ahead (item 23).

## Release
1. All 23 items ticked in PROGRESS.md, each round's release branch merged.
2. The 0.3.0 resource check (item 23) against the v0.2.6 baseline on the
   HTPC: anything over the thresholds is investigated and explained or
   fixed first.
3. Bump the five version files to 0.3.0, release PR, the user pushes the
   tag, then check the release (AGENTS.md, "Releasing and wrapping up").
4. Wrap-up: docs (HANDOFF, STATE, PLAN S17 as-built notes, PROGRESS,
   README for the user-facing changes) and a new `docs/review-*.md`.

## Out of scope for 0.3.0
Autoplay of the next episode (to be designed with the user), watchlist,
refresh-rate switching, external subtitle download, syncing settings
between PCs.
