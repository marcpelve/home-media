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
