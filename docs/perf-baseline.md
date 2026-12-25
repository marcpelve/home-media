# Resource baseline (lightweight check)

Memory and CPU of a running Home Media, measured with `scripts/measure.ps1`
(60 s per scenario, one sample a second). Used for v0.3.0's lightweight
check (`docs/plan-v0.3.0.md`, item 23): the 0.3.0 release candidate is
measured the same way on the same PC, and anything over **+15% memory or +2
points of CPU** in a scenario is investigated (explained or fixed) before
the release.

- **WS:** working set, the RAM in use.
- **Private:** memory only that process owns; the better number for growth.
- **CPU:** a share of the whole machine (all cores = 100%).

## v0.2.6 on the HTPC (DESKTOP-38VFT36), 2026-12-07

Averages over 60 s, with peaks in brackets.

| Scenario | Total WS MB | Total Private MB | Total CPU % | WebView2 WS MB | Backend WS MB | Backend CPU % | mpv WS MB | mpv CPU % |
|---|---|---|---|---|---|---|---|---|
| Idle (Home, untouched) | 592 (654) | 333 (395) | 0.06 (0.4) | 482 | 76 | 0.05 | - | - |
| Browsing (rows, title pages) | 909 (1103) | 636 (819) | 2.2 (9.4) | 786 (977) | 88 | 0.8 (8.2) | - | - |
| Playing an episode | 1244 (1263) | 945 (952) | 3.0 (7.2) | 435 | 92 | 0.5 (5.8) | 683 | 2.3 |
| Downloading | 622 (741) | 356 (473) | 5.0 (7.1) | 495 | 93 | 4.9 (7.1) | - | - |

The shell (the app window) was 34 MB and ~0% CPU in every scenario.

**Notes for 0.3.0:**
- **WebView2 is most of the memory**: 480-790 MB, against the backend's
  75-95 MB. It grows while browsing (posters, title pages) and settles back.
  The 0.3.0 UI work (Settings, the source list) shows up here.
- **The backend uses ~5% CPU while downloading** against ~0% idle. That fits
  the per-64 KB database write in the download loop. Item 20 (lighter
  progress writes) should bring it down: a direct before/after check.
- **mpv's CPU is low (2.3%)** thanks to hardware decoding; its ~680 MB is
  mostly video buffers.
- **While playing,** 0.3.0 moves progress saving into the backend (item 6).
  Expect a small backend change there, against the webview no longer
  polling.

Raw rows: `%LOCALAPPDATA%\HomeMedia\logs\measure.csv` on the HTPC.

## v0.3.0 release candidate on the HTPC (DESKTOP-38VFT36), 2026-12-08

Same script and scenarios as the baseline; local build of release/v0.3.0
with the same pinned mpv as 0.2.6 (shinchiro 20261111), installed over
0.2.6. Averages over 60 s, peaks in brackets; change against 0.2.6 after
the arrow.

| Scenario | Total WS MB | Total Private MB | Total CPU % | WebView2 WS MB | Backend WS MB | Backend CPU % | mpv WS MB | mpv CPU % |
|---|---|---|---|---|---|---|---|---|
| Idle | 571 (635) → -3.5% | 315 (380) | 0.09 (1.2) → +0.03 | 446 | 90 | 0.04 | - | - |
| Browsing | 914 (1039) → +0.6% | 632 (747) | 2.4 (13.0) → +0.2 | 775 (903) | 105 (115) | 1.3 (11.4) | - | - |
| Playing an episode | 1182 (1202) → -5.0% | 871 (891) | 2.1 (3.6) → -0.9 | 450 | 107 | 0.13 (1.0) | 591 | 1.8 |
| Downloading | 663 (812) → +6.7% | 391 (540) | 6.6 (9.2) → +1.6 | 513 | 116 (118) | 6.4 (9.2) | - | - |

**Gate (+15% memory, +2 points CPU): passed in every scenario.**

- **Playing is lighter:** the backend's CPU fell from 0.45% (peaks 5.8%) to
  0.13% (peaks 1.0%) now that it tracks progress itself instead of the
  webview polling it (item 6).
- **Downloading CPU rose 1.6 points** (backend 4.9 -> 6.4%) where item 20
  was expected to lower it. Still under the threshold. The script doesn't
  record download speed, and TLS/HTTP work scales with throughput, so the
  two runs aren't directly comparable: to check item 20 properly, log
  bytes per second next to CPU (a measure.ps1 improvement for next time).
- **The backend grew 15-23 MB in every scenario** (76 -> 90 MB idle): the
  source cache, the playback watcher, the HDR switcher. Watch it in the
  next release; the total is what the gate checks.
- The 0.2.6 and 0.3.0 rows are both in `measure.csv` on the HTPC.

## v0.5.0 and the v0.5.1 candidate on the HTPC, 2026-12-24 and 25

Same script, 60 s per scenario. 0.5.0 is the release (Python 3.12), 0.5.1 a
test build of v0.5.1/round-2 (0df6f54, Python 3.14). Averages:

| Scenario | 0.5.0: WS / private MB, CPU % | 0.5.1: WS / private MB, CPU % |
|---|---|---|
| Idle | 485 / 232, 0.07 | 494 / 240, 0.08 |
| Browsing | 879 / 603, 2.7 | 906 / 619, 3.2 |
| Downloading, 34 and 35 MB/s | 551 / 291, 6.7 | 586 / 319, 3.8 |
| Playing a 4K film | 2527 / 2252, 2.9 | 2570 / 2278, 3.4 |

Opening the app, ms from the start of its process until Home is drawn:

| | 0.5.0 (8 openings) | 0.5.1 (3 openings) |
|---|---|---|
| Backend process starts | 1,253-1,305 | 464-520 |
| Backend ready, inside its own start-up step | 838-855 | 33-36 |
| Home drawn | 3,279-3,442, median 3,351 | 1,801-1,910, median 1,810 |

- **Opening takes 1.5 s less.** For 0.5.0 a script started the app, for 0.5.1
  the user did from its icon (Defender stops the backend of an app opened by
  a script); that changes the start point by a few hundredths at most.
- 0.5.0 right after a restart of the PC: 4,105 ms. Not measured for 0.5.1.
- Within the gate: at most +6% memory, +0.6 points CPU. The backend is about
  10 MB larger in every scenario.
- **mpv uses 2.0 GB for a 4K HDR film** (1,982 and 2,008 MB, two runs), against
  591 for an episode in 0.3.0: decoder and interpolation frames at 4K. No
  frame was dropped in either measured minute; the graphics chip was 70-73%
  busy.

## Home load: Continue Watching (v0.3.0 item 10, 2026-12-08)

`scripts/measure_home.py` on the dev PC, against a copy of the user's DB
(49 titles with progress, 9 cards; most titles are caught-up shows that
still need a TMDB lookup to know whether a new episode aired). Cold = the
copy's cached title details deleted first; warm = straight after. Three
runs each, medians:

| | Cold | Warm | TMDB requests (cold) |
|---|---|---|---|
| Old: one title at a time, plus IMDb id per show | 2,403 ms | 111 ms | 98 |
| New: up to 4 at a time, no IMDb lookup | 1,016 ms | 59 ms | 49 |

Cold is 2.4x as fast with half the requests; warm is faster too. The
change stays. Each load now logs `continue watching: N titles, M TMDB
fetches, X ms` in backend.log, for the HTPC.
