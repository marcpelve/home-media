# Project Handoff: home-media

**Date:** 2026-12-05 (evening)
**Branch:** `main` @ `5ce0867`, tagged and released as **v0.2.5** (plus the
docs PR that adds this file)
**Pick up here:** "Next steps" below. The improvement backlog starts at
`docs/review-2026-12-05-v0.2.5.md`.

## Where things stand
- **v0.2.5 is released** by CI (workflow green):
  - The release is published, not a draft.
  - `latest.json` says 0.2.5, has the signature and points at
    `Home.Media_0.2.5_x64-setup.exe`. The link downloads.
  - The `.nsis.zip` and both `.sig` files are present.
- **v0.2.4 was released earlier the same evening,** the same way.
- **Dev PC:** the user's in-app testing passed for every fix in v0.2.4 and
  v0.2.5, using branch builds from `scripts\build-test.bat`. The main
  checkout is brought to `origin/main` and rebuilt by `scripts\sync-main.bat`
  (run it after this docs PR merges).
- **Second PC (HTPC):** fresh-installed with v0.2.3. Its testing is what
  found the v0.2.4 bugs. It hasn't been confirmed on 0.2.5. Two checks are
  still open there: dismissing the Trakt dot, and Continue Watching filling
  in after the first Drive sync. The user deferred both to the next update.
- **GitHub** has only `main`. All fix, test, feat and release branches were
  deleted after merging.

## What changed (PRs #8-#10)

### Found by a fresh install on the second PC (v0.2.4, PR #8)
- **Torbox: only sources already in the account played.** Every other
  source failed with "could not get stream link". Torbox serves the plain
  `mylist` from a server-side cache, so a torrent added moments earlier
  never appeared in the old 3 × 2 s poll, and errors were swallowed.
  - Resolve now polls the `torrent_id` that `createtorrent` returns, with
    `bypass_cache=true`, for up to about 15 s. If there's no id, it searches
    by hash.
  - Torbox's error codes become readable reasons in the alert.
  - Network failures say "Couldn't reach Torbox" (they used to be a bare 500,
    shown as "Failed to fetch").
  - `POST /sources/resolve` takes `season`/`episode` and picks that episode
    from a season pack, skipping samples.
  - Code: `backend/app/torbox.py`, `routers/torbox.py`.
- **A fresh install got no Continue Watching from Drive.** `_merge_doc`
  skipped any doc whose title wasn't in the local DB. A doc with valid watch
  progress now creates its title, with the doc's timestamps, so nothing is
  pushed back.
- **Continue Watching dropped a show once every *started* episode was
  done.** Finishing S8E9 removed The Rookie with E10-18 still to watch. It's
  now "up next":
  - after the furthest completed episode, it resumes an unfinished later
    one, else the next *aired* one (`next_aired_episode`, using TMDB
    `last_episode_to_air`);
  - cards are ordered by when you watched (`completed_at`);
  - `routers/library.py`.
- **The Trakt import imported almost nothing.** Trakt history items put
  `show` *next to* `episode` and date the play in `watched_at`; the parser
  looked for `episode.show` and `played_at`. The tests used the same wrong
  shape, so they passed. Now:
  - the fixtures copy Trakt's real format (`REAL_HISTORY`);
  - a re-import fills in watch dates the broken import left empty;
  - the dev PC imported about 2,000 items.
- **The Trakt dot can be dismissed:** "Don't use Trakt" in its tooltip.
  Setting `trakt_dot_dismissed`; Settings → Trakt brings it back.
- **The updater now stops the backend before installing.** On Windows the
  updater plugin calls `std::process::exit(0)` right after starting the
  installer, so the window-close handler that kills the backend never ran.
  The backend held `resources\home-media` open and stayed on :8790, where
  the next launch would reuse the old one. `install_update` (lib.rs) now
  downloads, calls `stop_backend`, then installs. It only takes effect for
  updates made *from* 0.2.4 or later.

### Context menu and unmark watched (v0.2.5, PRs #9, #10)
- **One menu component** in `main.js` (`openContextMenu`, styles `.ctx-menu`).
  It opens by right-click, the Menu key / Shift+F10, or holding Enter for
  1.4 s (`HOLD_MS`; a bar fills across the card). A short Enter press now
  activates on *release*. The keys are taken in a document capture
  listener, so a card's Enter never reaches the older handlers.
  - Target: a focused episode card, else the focus-map card (Home's keyboard
    highlight), never a card that kept DOM focus from a click.
  - New card types get a menu by setting `card._ctxMenu`.
- **Menus:**
  - Poster cards act on the whole title. Movie: Play, Open details,
    Mark/Unmark watched. Show: Open details, Mark/Unmark show watched.
    Continue Watching adds Play S/E for shows and Remove from Continue
    Watching.
  - Episode cards: Play, Mark/Unmark episode, Mark watched up to here,
    Mark/Unmark season.
  - The labels, and the detail page's buttons, say what a click does for the
    current selection. Cards update straight away.
- **Backend:**
  - `POST /watch/uncomplete` keeps the row (completed 0, position 0, fresh
    `updated_at`) so sync carries it.
  - `/watch/complete` takes `episodes`.
  - `GET /watch/progress/{id}/watched`.
  - `POST /watch/hide` + table `continue_hidden` (local only).
  - Season and show marking only mark aired episodes not already marked, and
    keep existing watch dates.
  - Continue Watching ignores rows that are neither watched nor started.
- **Fixed:** "Mark season watched" used the episode count of the season shown
  when the page opened.

### Tooling (docs PR)
- `scripts/build-test.bat <branch>`: test build of a pushed branch in the
  reusable `C:\ai\repos\home-media-test` worktree (tests first).
- `scripts/sync-main.bat [nobuild]`: after a release, the main checkout =
  `origin/main`, merged-and-deleted local branches removed, worktrees pruned,
  build logs cleared, main rebuilt. It runs from a copy in `%TEMP%`, because
  `git pull` can rewrite it mid-run.
- `desktop/tests/smoke_context_menu.py`: the first headless browser test, 38
  checks. TMDB is faked; the writes go to a real backend, so run it only
  against a throwaway dev backend (`--dev-backend`).
- `.gitattributes`: `.bat` files are CRLF on checkout.

## How work is done (agreed 2026-12-05)
1. Runtime experiments first where possible.
2. Push a branch, with no PR yet. The user builds it with
   `scripts\build-test.bat <branch>` and tests it on the dev PC.
3. Open a PR only after the user confirms. Fixes from one test round ship as
   one PR (a release branch); separate fix PRs conflict in STATE.md.
4. Commits are under Marc Pelve, with no AI lines. PRs opened through
   Claude's GitHub access get a "Generated by Claude Code" footer, which the
   user deletes.
5. Release: bump five files (AGENTS.md, "Releasing and wrapping up"), open a
   release PR, then the user merges and pushes the tag; Claude's access gets
   a 403 on tag pushes. Then check the release, delete the merged branches,
   run `sync-main.bat`, and update the docs, ending with a new
   `docs/review-*.md`.

## Next steps
1. **Merge the docs PR, then run `scripts\sync-main.bat`** on the dev PC.
   The first time, run it from a copy outside the repo or after a manual
   `git pull`, because the main checkout doesn't have `scripts\` until the
   pull. It ends with a local build of main.
2. **Update the second PC to v0.2.5** with the in-app updater, then do the
   two deferred checks (Trakt dot, first-sync Continue Watching). From 0.2.3
   the updater has no fix yet, so if the installer can't write a file, end
   `home-media.exe` in Task Manager and click Retry.
3. **Work through `docs/review-2026-12-05-v0.2.5.md`.** First: parallel TMDB
   lookups for Continue Watching (§1.1), the "not cached" expiry (§1.2), and
   stopping mpv before an update (§1.5).
4. Still open from before: publish the Google OAuth consent screen; bump
   CI's pinned mpv when shinchiro prunes it; the mpv command lock
   (`docs/review-2026-12-05.md` §1.2).

## Gotchas learned
- **Torbox's `mylist` is cached on their side.** Use `bypass_cache=true`, and
  poll a just-added torrent by its id.
- **Build API fixtures from the API, not from the code under test.**
- **Sync never deletes.** Undo by writing a newer row.
- **A Trakt import stamps `updated_at` with the import time.** Order by
  `completed_at` when "when was it watched" matters.
- **TMDB details are cached for 7 days.** Anything that depends on airing
  data (up-next) lags by up to a week (review §1.1, §1.4).
- **Holding Enter vs a tap:** a tap fires on keyup. Don't add Enter handlers
  that act on keydown for cards; set `card._ctxMenu` and a click handler.
- **The sandbox can't push tags, delete GitHub branches or run Windows
  scripts.** The user runs `.bat` files and pushes tags; files reach the PC
  through connected folders.
- Still true:
  - `desktop.exe` reuses anything on 127.0.0.1:8790;
  - the dev uvicorn uses `data/`, the packaged app `%LOCALAPPDATA%\HomeMedia`;
  - the dev backend reads `DB_PATH` only from `backend/.env`.

## References
- **Data + DB (installed app):** `%LOCALAPPDATA%\HomeMedia\`. The settings
  table holds the Torbox, TMDB, Trakt and Drive credentials; never print or
  commit them.
- **Logs:** `%LOCALAPPDATA%\HomeMedia\logs\{shell,backend}.log`. Torbox
  resolve failures log a "resolve <hash>:" warning naming the step.
- **Scripts:** `scripts\build-test.bat`, `scripts\sync-main.bat`, and
  `desktop\src-tauri\build-tauri.bat` (main checkout only).
- **Backlog:** `docs/review-2026-12-05-v0.2.5.md`, then
  `docs/review-2026-12-05.md`, then `docs/review-2026-11-28.md`.
- **Playback background:** `docs/playback-smoothness.md`.
