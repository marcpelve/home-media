# home-media v0.4.0: plan

Scoped with the user on 2026-12-08, after v0.3.1. The headline is anime
done properly: (A) real seasons where TMDB lumps them into one, and (B)
anime-specific sources for the shows Cocoscrapers can't find. Other
improvements can join the release (section C); the user picks which.
Effort: **S** < 1 hr · **M** a few hours · **L** a day or more. File and
line references are to `main` @ `0e39237` (v0.3.1); re-check them before
editing.

Work as in docs/plan-v0.3.0.md, "How to work through it": one release branch
per round, the user builds it with `scripts\build-test.bat <branch>`, the PR
opens after they confirm, UI changes get a faked browser test, no new
runtime dependencies unless an item says so.

## Why
- Blue Box S1E26 found no sources. TMDB keeps Blue Box as one season of 37
  episodes: its season 2 (from October 2026) is TMDB's S1E26 onwards.
  Release groups name those files "Ao no Hako S2 - 01" or "Ao no Hako - 26";
  Cocoscrapers searches "Blue Box S01E26", which matches neither, and the
  Torbox file picker (`backend/app/torbox.py`, `pick_file` /
  `_episode_patterns`) only knows `S01E26` and `1x26`.
- The detail page shows one "Season 1" of 37 episodes, where the user wants
  the real seasons with their episodes inside them.

## The survey (2026-12-08)
`scripts/anime_survey.py` collected, from TMDB, the top 200 Japanese
animated shows by popularity and by vote count, plus the user's own anime:
330 shows, each with its seasons, every episode's numbers and air date, all
episode groups (with their episodes) and the TheTVDB id. The output (about
10 MB) went to `%LOCALAPPDATA%\HomeMedia\logs\anime_survey.json` on the dev
PC; it isn't in the repo.

It was compared with a reference built from the community mapping
(Anime-Lists `anime-list-master.xml`: AniDB entry -> TheTVDB season) and
manami's anime-offline-database (episodes per AniDB entry). The reference is
noisy for long runners and for shows still airing; mismatches were checked
by hand.

- **TMDB is right most of the time.** For 216 of the 289 shows with a
  reference, TMDB's seasons already matched. Most other mismatches are old
  or long-running shows (Pokémon, Doraemon, Bleach) where TMDB's layout is
  reasonable and the reference is the weak side.
- **The problem is modern seasonal anime that TMDB lumps together.** 29
  shows had fewer TMDB seasons than the reference. 22 have a community
  episode group named "Seasons" (or close: "Production Seasons", "Seasonal
  order") that covers every aired episode once and gives the real seasons:
  Jujutsu Kaisen 59 -> 24/23/12, Solo Leveling 25 -> 12/13, Blue Lock 38 ->
  24/14, Frieren 38 -> 28/10, Re:Zero 85 -> 25/25/16/19, Apothecary Diaries
  58 -> 24/24/10, Blue Box 34 aired -> 25/9, Oshi no Ko, Dan Da Dan, Kaiju
  No. 8, Hell's Paradise, Dress-Up Darling and others. The other 7 are old
  shows or reference noise.
- **The groups are kept current.** Blue Box's group already holds the 9
  aired season-2 episodes. Groups that lag behind are long runners (One
  Piece, Boruto, Detective Conan).
- **Group episodes keep their TMDB numbers.** Every group was matched to
  the show by TMDB season + episode number, so a group is the conversion
  table between the real seasons and TMDB's numbering.
- **Air-date gaps are not a safe automatic rule.** Of the 9 shows a "gap
  over 60 days" rule would have split, most came out wrong: broadcast
  breaks and hiatuses (Detective Conan, Boruto, Samurai Champloo) or one
  season's mid-season break (Sakamoto Days). No lumped modern show needed
  it.
- **The mapping's TMDB seasons are out of date.** Anime-Lists still lists
  a TMDB season 2 for Blue Box, Solo Leveling, Hell's Paradise and Dress-Up
  Darling, which TMDB now keeps as one season. Its AniDB / TheTVDB / MAL ids
  are still the best mapping for sources (part B).
- **The user's anime follow the top-200 pattern.** 15 shows: 11 already
  right in TMDB (One-Punch Man, Mob Psycho 100, Spy x Family, Call of the
  Night, ...); 4 lumped (Jujutsu Kaisen, Solo Leveling, Blue Box,
  Apothecary Diaries), and each has a "Seasons" group that's right.

## A. Real seasons for anime

### Principle: display only, storage stays TMDB
Watch progress, sync, Continue Watching, "next aired episode", the progress
bars, downloads and the source cache all keep TMDB's (season, episode).
Only what the user sees changes. Existing rows need no migration (Blue Box's
S1E1-25 stay as they are), both PCs stay compatible, and a wrong layout can
never corrupt progress.

### A1. Pick a layout per show (backend) · M
- Anime: TMDB genre Animation (16) and Japanese (`original_language` "ja"
  or "JP" in `origin_country`). Everything else is untouched: no extra
  requests.
- For anime, fetch `/tv/{id}/episode_groups` and the details of the
  candidates (`/tv/episode_group/{gid}`), through the TMDB cache: the
  group list for TTL_DETAILS, a group's details like an airing show's
  seasons (a day while airing). Two to four extra cached requests per anime.
- Choose a group when all of these hold, else keep TMDB's seasons:
  - its name means seasons: "Season(s)", "Production Seasons", "Seasonal
    order", "TV Seasons", "Temporadas", "Staffeln", "Saisons" (survey
    names); prefer type 6 (production) when there are several;
  - it covers every aired regular episode exactly once;
  - it has more seasons than TMDB's own layout.
  Aired episodes the group doesn't hold yet (a lagging group) go on the end
  of its last season, in TMDB order.
- The layout: display seasons, each with its number, its name (the group's
  sub-group name), and its episodes in order: display episode number,
  TMDB season + episode, name, overview, still, air date. Confirm in A1 that
  `/tv/episode_group/{gid}` returns the episode fields (name, overview,
  still_path); if not, fill them from the TMDB season responses.
- API: the title response (`GET /tmdb/title/{id}?type=tv`) gains `layout`
  (null when TMDB's seasons are used) and `layout_choices` (TMDB order plus
  every group that covers all aired episodes, for A2). A helper converts
  both ways: display (S, E) <-> TMDB (S, E), and TMDB (S, E) -> absolute
  number.
- Tests: fixtures cut from the survey (Blue Box, Jujutsu Kaisen, Solo
  Leveling, One Piece's lagging group, a show with no group, a correct
  TMDB show, a non-anime show); the rule's choices; the conversions both
  ways; no extra requests for non-anime.

### A2. Per-show layout choice · S-M
- Detail page, for anime with more than one choice: "Season layout: TMDB
  order / <group name> ...". For debatable groups, e.g. Black Clover's
  "Seasons" follows the English release's 4 seasons.
- Stored per title (tmdb_id, type) in a small table; the automatic choice
  applies when there's none. Local only at first (both PCs choose the same
  automatically); sync it later if overrides turn out to matter.

### A3. Detail page from the layout · M-L
- The season dropdown, episode grid, air dates, ticks, progress and
  "Mark season/show watched" read the layout's display seasons.
- Every action (play, source list and prefetch, mark watched, downloads,
  delete) uses the episode's TMDB (S, E). The `seasonSel` / `episodeSel`
  proxies in `openDetail` (main.js ~1311) are the choke point: they return
  TMDB numbers while the UI shows display numbers.
- A display season can span TMDB seasons (rare): progress for it comes from
  each TMDB season involved.
- Opening a title at an episode (Continue Watching, deep links) converts
  TMDB -> display to select the right season and card.
- Test: a browser test with a faked Blue Box layout: Season 2 lists the
  right episodes, playing "S2 E1" sends TMDB S1E26, marking Season 2
  watched marks S1E26-34.

### A4. Display numbers everywhere else · M
Wherever an episode is labelled: Continue Watching card and its menu
("Play S2 E9"), Now Playing, the Downloads screen, the library title page,
the play-status messages. The backend adds `display_season` /
`display_episode` to the items it already returns (Continue Watching,
downloads, library) for anime with a layout.

### A5. Measure · S
Home load and Continue Watching (scripts/measure_home.py) and the detail
page open, before and after: the layout must add no visible delay (cached
after the first open).

## B. Anime sources

### B1. IDs and numbering · M
- A local copy of Anime-Lists `anime-list-master.xml` and manami's
  anime-offline-database (minified), downloaded to the data folder and
  refreshed weekly in the background (a failed refresh keeps the old copy).
  They give, per TMDB show and display season: the AniDB id, MAL / AniList
  / Kitsu ids, the titles (romaji, English, synonyms) and episode counts.
- Every anime episode then has: display (S, E), absolute number (its place
  in TMDB order), and its episode within the AniDB entry (a cour).
- Matching TMDB show + display season to an AniDB entry: by TheTVDB season
  first, checked against episode counts; this is where the mapping is
  noisy, so test it on the survey shows.

### B2. Providers · M-L
Torrent indexes only (they work with Torbox), each written here from the
approach in Otaku Testing (GPL-3.0; no code copied):
- **AnimeTosho**: search by AniDB id (+ episode), JSON; exact matches.
- **nyaa.si**: RSS search by title variants with episode terms ("- 09",
  "S2 - 09", "S02E09", absolute "- 34"), and complete-season packs for
  finished seasons.
- Later, if coverage is thin: SeaDex (curated best releases) and Torrentio's
  anime mode (Kitsu ids).
Streaming-site scrapers (HiAnime, Gogoanime, AnimePahe, ...) are out: no
debrid, they break constantly.

### B3. Search for anime titles · M
- Anime titles run B2's providers alongside Cocoscrapers; results are
  merged by hash and go through the same Torbox cached check, ranking and
  1080p filter. Anime gets a lower seeder minimum (old nyaa releases are
  thinly seeded; Torbox's cache matters more).
- Tags from release names: release group, "Dual Audio", "Multi-Subs",
  batch / season pack.
- The source cache key stays (tmdb_id, type, TMDB season, TMDB episode),
  so the background prefetch keeps fetching the right list: the provider
  choice happens inside the backend's search.

### B4. File picking in packs · S-M
`pick_file` learns anime names: "- 09", "S2 - 09", "E09", "S02E09" and the
absolute number, using A's conversions, with the same "not 091" guard.
Test: real-looking pack listings for Blue Box, Jujutsu Kaisen and a long
runner.

### B5. Check · S
Blue Box S2 E1 (TMDB S1E26) finds cached sources and plays; spot checks on
10 survey shows (new, finished, long-running); one non-anime title shows
no change.

### As built (round 2, 2026-12-08)
`scripts/anime_source_probe.py` asked every candidate about five episodes
(Blue Box, Solo Leveling, Jujutsu Kaisen and Apothecary Diaries S2E1, plus
Spy x Family S3E2):
- **nyaa.si's RSS search found all five**, 10-75 results per query, in
  every naming style: "Blue Box S02E01", "2nd Season - 01" (Erai-raws),
  absolute "- 25" and "(25-47) [Batch]" (SubsPlease).
- **TorBox's Search API** (search-api.torbox.app, which searches nyaa and
  AnimeTosho by anime id) and **AnimeTosho's feed** didn't resolve on the
  dev PC's network (DNS), so neither is used. TorBox's search would be the
  lighter option if it becomes reachable.

So B1-B3 became one module, `backend/app/anime_sources.py`, with no ID
mapping download:
- titles from TMDB (the "Romaji" alternative title, then TMDB's name);
- numbers from the season layout (`seasons.episode_numbers`: real,
  absolute, TMDB);
- up to five nyaa queries per episode (two at a time); every result's name
  is parsed and kept only if it holds the episode, packs included
  (`episode_matches`, tested on the probe's 105 real names);
- Cocoscrapers searches by the real numbers too, and both lists are merged
  by hash, 1080p and up, nyaa's seeder minimum 2;
- audio tags "Dual Audio" / "Dub" and "Season Pack"; ranking puts Dual
  Audio first only when a dub is wanted (audio language not Japanese and
  "prefer original audio" off), and otherwise sinks dub-only releases.
B4 (file picking in packs) is in `torbox.pick_file`.

## D. Round 3 (2026-12-09)
Picked by the user from a list of improvements:
- **Rewatch resets progress.** Playing something already watched puts it
  back in progress once you're 2 minutes in (`REWATCH_RESET_MS`,
  `watch.upsert_progress(restart=True)`).
- **Faster test builds.** build-test.bat skips the backend tests,
  PyInstaller and staging when backend/ is the tree already staged, and the
  browser tests when desktop/src and desktop/tests last passed unchanged
  (git tree hashes in %TEMP%); `FORCE=1` runs everything. run_all.py runs
  the browser tests 4 at a time (66 s instead of ~165 s).
- **Library cards show progress**, like Home and search cards; the library
  title page shows a bar per episode.
- **Download season** (episode menu): the top source of each aired episode,
  like one-click Download. A backend job (`app/season_downloads.py`,
  `POST /downloads/season`) finds and starts each episode; it skips
  episodes already downloaded or downloading, keeps at most two downloads
  running (it resolves an episode only when a slot is free, so the link is
  fresh), and tries up to three sources per episode. Jobs live in memory:
  quitting stops one, and running it again picks up where it stopped. The
  Downloads page shows each job with its failures, and Stop / Dismiss.
  First test (The Apothecary Diaries S3, 10 episodes): 9 downloaded; E01's
  download got an HTTP 400 a second after its torrent was added to TorBox,
  and E10's lookup found nothing because every provider timed out while
  two downloads (~110 MB/s together) took the bandwidth. So once its
  downloads are done, a job now tries every episode that isn't there once
  more, and a download's HTTP error body goes to backend.log.
- **Picker row** (the user found it crowded): Play, Sources, then two
  groups that open their choices beside them: Download (this episode, the
  season) and Watched (the season, the show). The "Mark episode watched"
  button is gone (it is in the episode's menu): it acted on whichever card
  the mouse last crossed on the way up. Episode cards are now selected
  only after the mouse rests on one for 250 ms, and Play's label follows
  the selection (it kept the episode the page opened on).
- **Season name** (plan B, approved): a heading over the episodes with the
  season's own name, its aired episode count and year, only when the name
  says more than "Season N" (anime layouts, and TMDB's named seasons).
- run_all.py runs a test that failed in the parallel run again on its own
  (smoke_context_menu timed out on the dev PC with four browsers at once).

### Decided for later releases (2026-12-09)
- **0.5.0, play next and skip intro:** a bundled mpv Lua script draws the
  buttons and talks to the backend over the IPC pipe. Auto-play on by
  default, a 10 s countdown in the credits, "Still watching?" after 2
  episodes in a row. Next button at the credits chapter or 90%, prefetch
  at 85%, HDR kept only when the next file is HDR too, pressing Next marks
  the episode watched. Skip intro only when its times are known (chapters;
  AniSkip for anime, to be probed).
- **0.6.0, refactor and workflow:** tests in GitHub Actions, main.js split
  into files by area, other code and workflow cleanups. *(Update 2026-12-23:
  done in 0.4.5. 0.6.0 is now UI/UX improvements.)*

## C. Other improvements (candidates; the user picks)
- Review 2026-12-08 §6 (S): quitting gives up before the backend stops
  waiting (`leave_sync` timeout below the frontend's 15 s).
- Review §9 (S): the background sync loop hides per-title failures.
- Review §7 (L): split main.js (now ~4,300 lines). A3 rewrites much of the
  detail page, so either split first or split the detail page as part of
  A3.
- HTPC checks with the 0.3.1 tools: `measure.ps1 -Label downloading` (now
  with dl_mb_s) and one `HM_TRACEMALLOC=1` session for review §4.
- Not planned unless asked: review §1 (tests in CI, declined 2026-12-08),
  §2 (HDR between back-to-back episodes; needs auto-play next).

## Decisions (2026-12-08)
1. Download file and folder names for anime with a layout use the real
   numbers ("Blue Box/Season 02/Blue Box S02E01.mkv"). The rows keep TMDB's
   season/episode for dedupe, playback and delete; two new columns
   (display_season, display_episode) carry the real ones for names and
   labels.
2. Season names: "Season N", with the group's own name for the season as a
   subtitle when it says more than that. More use of group names (e.g. in
   the detail header) is a later, visual-only idea.
3. The layout choice syncs between the PCs from the start (an optional
   `season_layout` key in the title doc, newest wins; "auto" is a choice
   too, so going back syncs).
4. Section C for 0.4.0: review §6 and §9, and the detail page moves out of
   main.js into detail.js as part of A3 (not the whole §7 split).
5. Still open, for round 2: rank or filter anime sources by sub vs dub
   (Dual Audio), following the Language settings?

## Order
| Round | Items |
|-------|-------|
| 1 | A1, A2, A3, A4, A5 (seasons), plus the chosen small C items |
| 2 | B1, B2, B3, B4, B5 (sources) |
| Release | bump to 0.4.0 (AGENTS.md, "Releasing and wrapping up") |
