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

Not using Trakt? Nothing to do: since 0.4.3 there's no Trakt dot in the top
bar, and Home's recommendations don't use Trakt (below).

## Recommendations

The last two rows on Home are built from what you've watched here (synced
between your PCs), using TMDB's "people who liked this also liked" lists:

- **Recommended for You** mixes the recommendations for the last 10 titles
  you watched **in the tab you're on**; a title several of them point to
  comes first. A tab needs two watched titles to have this row.
- **Because You Watched <title>** (the very last row) is for the title you
  watched most recently **in the tab you're on**: the last movie on Movies,
  the last show on TV, the last anime on Anime (and the last anime show or
  movie under Shows / Movies), the last of anything on All. A tab where you
  haven't watched anything yet has no Because row. It skips what the row
  above already shows, unless that would leave it almost empty.

Neither shows anything you've already watched or removed from Continue
Watching. They follow the All / Movies / TV / Anime tabs like every other
row, and the Anime tab has them at the bottom too. TMDB's lists are cached
for a day.

## Continue Watching and marking watched

Continue Watching shows what to watch next. A show stays in the row until
you've watched every episode that has aired: after the last episode you
finished, it offers the next one (or the one you're part-way through). Cards
are ordered by when you last watched.

Every card has a menu. Open it by **right-clicking**, pressing the **Menu
key** (or Shift+F10), or **holding Enter for about 1.4 seconds**; a red bar
fills across the card while you hold. A short Enter press still plays or
opens the card, when you let go of the key.

- **A movie:** Play, Choose source…, Download, Open details, Mark watched /
  Unmark watched.
- **A show:** Open details, Mark show watched / Unmark show watched. On
  Continue Watching it also has Play (the next episode), Choose source… and
  Download.
- **Continue Watching** cards also have **Remove from Continue Watching**.
  This syncs to your other PCs through Drive; the title comes back (on every
  PC) when you watch something in it again.
- **An episode** (on a show's page): Play, Choose source…, Download,
  Download season, Mark / Unmark episode watched, Mark watched up to here,
  Mark / Unmark season watched. Episode cards show the air date ("Airs Jun 3,
  2026" when it hasn't aired yet).

A show's page has Play (it names the selected episode), Sources, and two
buttons that open their choices beside them: **Download** (this episode or
the whole season) and **Watched** (the season or the whole show). Marking
one episode is in that episode's menu. An episode is selected when the
mouse rests on it for a moment, so moving up to the buttons doesn't change
it. Marking a season or show only marks episodes that have aired.
Unmarking also resets the saved position. A whole season or show asks first
and says how many episodes it clears, because that can't be undone. Changes
sync to your other PCs through Drive.

Every poster card, in the Library too, shows how far you are: a bar (a
movie's position, or a show's watched episodes out of those aired) and a
check when you're done. Watching something again puts it back in progress
once you're two minutes in.

## Anime

Anime that TMDB lists as one long season (Blue Box, Solo Leveling, Jujutsu
Kaisen, The Apothecary Diaries) show their real seasons, from TMDB's
season groups: "Season 2, E1" instead of "Season 1, E26", everywhere in the
app. When a show has more than one way to split its seasons, **Season
layout** on its page picks one, and the choice syncs to your other PCs. A
season with its own name (Mob Psycho 100's "Mob Psycho II") shows it under
"Season N" and as a heading over the episodes.

Sources for anime also come from nyaa, searched by the real season and
episode and by the absolute number, season packs included. Tags say
**Dual Audio**, **Dub**, **Season Pack**, **EN Subs** or **No EN Subs**.
With original audio wanted (Settings -> Language), English-subtitled
releases come first and dub-only ones last; with a dub wanted, Dual Audio
comes first. A pack only plays if it has the episode, and full subtitles
are picked over "Signs & Songs" ones.

## Anime tab

Home, Search and Library have **All**, **Movies**, **TV** and **Anime** tabs.
Movies and TV leave anime out; **Anime** shows only anime, with its own
**All**, **Shows** and **Movies** tabs underneath. Each screen remembers
the tab you left it on.

Anime here means Japanese animation (TMDB's Animation genre with Japanese
as the original language, or made in Japan), so Solo Leveling counts and
Arcane stays under TV. Home's Anime tab has its own rows: your anime in
Continue Watching, Airing This Week, Popular, New (the last 90 days) and
Top Rated. In the Library, a downloaded title counts as anime once its page
has been opened.

## Google Drive sync

Settings -> Accounts -> Google Drive -> **Connect Drive**, then sign in
to Google in the browser. (Up to 0.4.4, and in builds made without a Google
client, enter an OAuth client ID and secret under "Drive credentials"
first.) After that:

- If Google rejects the stored sign-in (revoked, or expired), the app keeps
  working without sync. An amber **Google Drive** dot appears in the top bar,
  and Settings -> Accounts shows **Reconnect Drive**. Sign in again in the browser
  tab it opens; the panel updates and syncs straight away.
- **Disconnect** forgets the sign-in on this PC only. Nothing in Drive is
  deleted, and the credentials and the HomeMedia folder are kept, so
  connecting again is one click.
- **Quitting** (the power button, or the window's X) saves your position,
  stops mpv and pushes what changed on this PC, in about 3 seconds. It asks
  first only while a download is running. If Drive doesn't answer, the app
  closes anyway, and the next sync from this PC sends what was left.
- **The panel:** **pending** is how many titles have changes on this PC
  that Drive doesn't have yet (progress pulled from your other PC doesn't
  count). **Sync now** updates it and **Last sync** straight away; times are
  your local time.
- **Every 5 minutes** the app syncs in the background. Since 0.4.3 it
  downloads only the titles that changed on Drive since its last look
  (backend.log: `..., 0 read, 156 unchanged`).
- **What the app can see:** since 0.4.2 it asks Google only for the files
  it created itself (the `drive.file` permission), which is the HomeMedia
  folder and its files. It can't see anything else in your Drive.
- **After updating to 0.4.2,** a PC whose sign-in stops working needs one
  **Reconnect Drive**. Reconnecting finds the existing HomeMedia folder.
- **Your own Google Cloud project** (when you build the app yourself): set the
  `DRIVE_CLIENT_ID` and `DRIVE_CLIENT_SECRET` environment variables, or
  repository secrets for releases, to build your client in. Publish the OAuth app (Google Auth
  Platform -> Audience -> Publish app), or sign-ins die about every 7 days.
  Publishing needs a home page, privacy policy and terms link on an
  authorized domain (Branding). With only `drive.file` under Data Access,
  no verification is needed. Keep the same OAuth client: a new one can't
  see the HomeMedia folder the old one created.
- **Privacy policy:** https://marcpelve.github.io/home-media/privacy.html

## Playback

**Play** plays the best source with one press; a small box shows each step
(finding sources, getting the stream from Torbox, starting the player).
**Sources** (next to Play) and **Choose source…** in a card's menu open the
full list, with Download. Settings -> Playback -> Play button can make Play
always open the list, or, when the top source fails, try the next ones (up
to 3) instead of opening the list. Source lists are kept for 30 minutes per
episode; **Refresh** in the list searches again.

**Next episode** (since 0.5.0): from 88% of an episode, moving the mouse
over the video brings up a **Play next** button; it goes again when the mouse
stops. A 10-second countdown to the next episode starts at the credits when
the file marks them, and otherwise over the last seconds. **Enter** or a
click plays it at once, **Cancel** (or Esc) lets this one end. After two episodes in a row that you didn't touch, it asks if you're
still watching. The next episode's source is found beforehand, so it starts
at once, and a downloaded one is used first. The one you leave counts as
watched. Now Playing has a **Next episode** button too, at any time.
Settings -> Playback -> Next episode turns the automatic part off.

**Skip intro** (since 0.5.0): when an episode's file marks its intro as a
chapter, a **Skip intro** button shows for the first 8 seconds of it, and after
that when you move the mouse. **Enter** or a click jumps to the end of the
intro. A marked recap ("Previously on") gets **Skip recap** the same way. Many
files don't mark them; then there's no button.

**Languages** (Settings -> Language): English audio and no subtitles for
English titles. A title in another language plays in its original language
with English subtitles (turn that off to always get English audio). Forced
subtitles (signs, foreign lines) always show.

**HDR** (Settings -> Playback -> HDR): when an HDR video starts and Windows
HDR is off, the app switches the display it plays on (the one the app's
window is on) to HDR before the film
starts (the screen goes black for a couple of seconds while "Starting the
player…" shows), and back when you stop. If you turned Windows HDR on
yourself, it's left alone.

**HDR on an SDR screen** (Settings -> Playback -> HDR -> On an SDR screen):
when the screen stays in SDR (switching off, or a display without HDR), the
player converts HDR to SDR itself. **Best quality** (the default) uses
mpv's best converter. **Low spec** uses a lighter one, for a PC where HDR
videos stutter and SDR ones don't (on the HTPC's 4K30 TV it brought a frame
from 39 ms to about 27 ms, inside the 41.7 ms a frame lasts). It switches
before the film starts (a moment of black), and if frames still keep
coming late, it switches that film to a simpler frame timing. Colours are
a little less accurate. Dolby Vision files with no HDR10 layer (profile 5)
always use Best quality: the lighter converter shows them green or purple.
So with Low spec on and the screen staying in SDR, releases that look like
Dolby Vision only (going by their name) go to the bottom of the source list
and Play picks them last. You can still choose one yourself.
The setting is per PC.

**Now Playing** closes by itself when the episode ends. Your position is
saved every 10 seconds while something plays, wherever you are in the app.

mpv plays fullscreen on the monitor the Home Media window is on, with hardware
decoding. Settings -> Playback -> Fullscreen mode picks how it shows video:

- **Exclusive fullscreen** (default): mpv takes over the monitor and times
  frames to its real refresh rate, with frame blending. It's the smoothest
  option. Switching away with Alt-Tab is slower, and the screen may blank
  briefly when entering or leaving fullscreen.
- **Fullscreen window**: a borderless window, so switching apps is instant.
  It's close to exclusive, but a little less smooth when your monitors run at
  different refresh rates.

Press `f` in mpv to leave or enter fullscreen. If you move mpv's window to
another monitor first, fullscreen follows it. Closing mpv saves your position,
like Stop: move the mouse and click the **X** at the top right, or press `q`. mpv's stats overlay (`i`) shows the refresh rate and
dropped or mistimed frames. Why the modes look the way they do (and how Kodi
compares) is in `docs/playback-smoothness.md`.

The app comes with its own mpv, and ignores a personal `%APPDATA%\mpv` folder
(since 0.5.0), so playback is the same on every PC. An mpv installed separately
isn't used or changed. Settings -> About shows which mpv it is, and warns if it
isn't the one this version was built with.

## Logs and troubleshooting

The installed app writes two logs to `%LOCALAPPDATA%\HomeMedia\logs\`:

- `shell.log`: what the app window did at launch. It says whether it reused
  something already on port 8790 or started the bundled backend, if the
  backend executable was missing (antivirus quarantine), and if the backend
  exited. If that happens while the app is open, the app starts it again, at
  most twice in 10 minutes; after that, **Retry** in the window does. On quit it logs `quit requested` and
  `stopped backend (graceful)` (or `(killed)` if the backend didn't stop
  within 5 seconds).
- `backend.log`: the backend (rotating, 2 MB x 4). It records the data paths,
  the mpv path and whether it was found, each mpv start (its monitor and
  playback mode), the Drive sign-in state, startup errors with full
  tracebacks, and refused browser requests. Each sync started from the app
  logs one line: `sync (quit|close): pushed=1 changed here, ...` when you
  leave, `sync (manual): ...` from Sync now. Playback logs the languages
  chosen, `hdr: ...` for each HDR decision, and Home logs
  `continue watching: N titles, M TMDB fetches, X ms`.

Settings -> About -> Logs opens the folder.

**Settings -> About** also shows the version and what it was built from: a
release's date and commit, or a test build's branch, commit and time. It
warns when the backend that's running comes from another build. Each start in
`backend.log` has the same details (`build=[...]`).

If the window opens but nothing loads ("Backend didn't start"), read
`shell.log` first, then `backend.log`.

## The database and its copies

Everything the app knows is in `%LOCALAPPDATA%\HomeMedia\home_media.db`. Google
Drive has the watch history too, but the settings, keys, sign-ins and the list
of downloads are only there. So once a day the app makes a small copy in
`%LOCALAPPDATA%\HomeMedia\backups` and keeps the last 14.

If the database is missing or damaged when the app starts, it puts the newest
copy back by itself and says so. What you watched since then comes back from
Drive. The damaged files are kept in `backups\damaged-<date>`.

To go back to a copy yourself: close the app, move `home_media.db` and, if they
are there, `home_media.db-wal` and `home_media.db-shm` somewhere else, and start
the app. For an older copy than the newest, move the newer ones out of `backups`
first. The copies hold your keys, like the database: don't share them.

## Downloads

Downloads go to `%LOCALAPPDATA%\HomeMedia\downloads` (Settings -> Storage
shows the folder and the space used): movies to `Title (Year)\`, episodes
to `Show\Season 01\Show S01E02.ext`. A failed download says why in the
Failed list; one cut off by quitting says "Stopped when the app closed".
Since 0.5.1 the app checks first that there's room (it keeps about 2 GB free),
and refuses a torrent that has no video in it.
"Download" in a card's menu takes the best source, like Play. Anime are
named by their real seasons (`Blue Box\Season 02\Blue Box S02E03.mkv`).

**Download season** (a show's Download button, or an episode's menu) asks
first, then downloads the best source of every aired episode in the
season, two at a time, skipping episodes you already have. If an episode's
best source fails it tries the next (up to 3), and once the downloads are
done it tries anything that failed once more. The Downloads page shows the
season with what it's doing and which episodes failed and why; **Stop**
starts no more episodes (the ones downloading carry on). Quitting stops it;
running it again picks up where it stopped.

## Building

- **Releases come from CI only.** Push a `v*.*.*` tag, and
  `.github/workflows/release.yml` builds the backend (PyInstaller), bundles a
  pinned mpv build, builds and signs the installer, and publishes it with the
  updater manifest. Started by hand (Actions > Release > Run workflow) it
  does all of that except publishing. Don't upload locally built installers to a release.
- **Test a branch** (dev PC): `C:\ai\repos\home-media\scripts\build-test.bat
  <branch>` builds a pushed branch in a separate, reusable worktree
  (`C:\ai\repos\home-media-test`) after running the backend tests and the
  browser tests (`desktop\tests\run_all.py`), with the package versions of
  `backend\requirements*.txt`. Run it from the main checkout, never from the test
  worktree. Then run
  `C:\ai\repos\home-media-test\desktop\src-tauri\target\release\desktop.exe`;
  the installer for another PC is in `target\release\bundle\nsis\`.
- **After a release** (dev PC): `scripts\sync-main.bat` brings the main
  checkout to `origin/main`, removes local branches that were merged and
  deleted on GitHub, prunes worktrees, and rebuilds main
  (`sync-main.bat nobuild` skips the build).
- **Local build by hand:**
  1. `cd backend && .venv/Scripts/python -m PyInstaller backend.spec --noconfirm --distpath dist`
  2. Copy `backend/dist/home-media` to `desktop/src-tauri/resources/home-media`.
  3. Run `desktop/src-tauri/build-tauri.bat`. It refreshes `desktop/dist`
     (`npm run build`, which stamps content hashes onto the `.js` and
     `.css` files so the webview can't serve a cached old copy, and puts the
     pinned mpv next to the backend, downloading it the first time), and
     builds.
- The app window reuses **any** backend already listening on 127.0.0.1:8790.
  To test the bundled backend, stop the dev `uvicorn` first; otherwise you are
  testing the dev server.

See `PLAN.md` for the full design and phased build plan.
See `STATE.md` for the detailed log, `PROGRESS.md` for the phase checklist,
`HANDOFF.md` for the latest session handoff, `docs/review-2026-12-25-v0.5.1.md`
(then the older `docs/review-*.md` files) for the improvement backlog,
`docs/playback-smoothness.md` for the playback design, and `AGENTS.md` for
working conventions.
