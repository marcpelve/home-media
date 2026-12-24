# Playback smoothness: Kodi vs mpv, and the playback modes

Investigation of 2026-12-05 that produced the playback modes in v0.2.3
(`PLAYBACK_MODES` in `backend/app/mpv.py`). Read this before changing mpv's
launch options. Kodi references are to xbmc/xbmc master @ `29909d1`, mpv
references to mpv-player/mpv master @ `2a10615` (both 2026-12-05).

## Conclusions
- **The problem only shows on a PC whose monitors run at different refresh
  rates.** The dev PC has a ~160 Hz main monitor and a 60 Hz second monitor.
  Since Windows 10 2004, the Windows compositor (DWM) runs at the **highest**
  rate of all monitors, so a window on the 60 Hz monitor gets its frame timing
  from a 160 Hz clock.
- **Kodi isn't bothered by that; mpv was.** Kodi (with "Sync playback to
  display" off, its default) picks the frame due by the PC's clock on every
  render pass and never reads presentation feedback. mpv reads DXGI's
  "displayed at" feedback to time frames. Through the compositor that feedback
  is wrong (§3), so mpv dropped and repeated frames that weren't late. Its
  stats show these as "Mistimed" and "Delayed".
- **Exclusive fullscreen** (`--d3d11-exclusive-fs=yes`) takes mpv out of the
  compositor, so the feedback becomes the monitor's real vsync. It's the
  smoothest mode and the default.
- **Fullscreen window** uses the older copy presentation model
  (`--d3d11-flip=no`), which gives mpv no feedback, so it ticks on its own clock
  like Kodi. It was judged at roughly 95% of Kodi's smoothness, on both the
  160 Hz and the 60 Hz monitor, and app switching is instant.
- **Tried and dropped:** a "Kodi-style" window (`--video-sync=audio`,
  `--swapchain-depth=1`). It presents each video frame once (25/s), so a frame
  that misses a compositor deadline stays late. It was the least smooth.
- **Not the cause:** the audio clock (`video-sync=desync` changed nothing) and
  the 10-bit swapchain (Kodi also uses 10-bit when the display supports HDR).

## 1. Symptoms and first fixes
- Test file: The Rookie S08E09, 4K HEVC 8-bit SDR, **25 fps**, E-AC-3 5.1,
  played on the 60 Hz monitor.
- **mpv was launched with no options** before v0.2.3, so it used mpv's
  defaults: `video-sync=audio`, no hardware decoding, windowed, on the primary
  monitor. Hardware decoding (`--hwdec=auto-safe`) and opening on the app's
  monitor came first.
- **25 fps on 60 Hz has no even cadence** (60 / 25 = 2.4 refreshes per frame:
  2,2,3,2,3...). With the default audio-clock timing, frame changes that land
  near a refresh boundary are decided by noise. `display-resample` makes the
  cadence deterministic, and interpolation blends the frames where the cadence
  steps.
- **Kodi was smooth with "Adjust display refresh rate" OFF**, so refresh-rate
  switching wasn't what made Kodi smooth here.
- **The clue:** mpv's stats showed `Refresh Rate: 60 Hz (specified)` but
  `~160 Hz (estimated)` on *both* monitors, a VSync ratio of 6.4 (160/25), and
  hundreds of Mistimed/Delayed frames.

## 2. What Kodi does (Windows, DirectX 11)
- **Fullscreen mode.** `videoscreen.fakefullscreen` defaults to `true`
  (`system/settings/settings.xml`), so Kodi uses a borderless fullscreen
  window, not exclusive (`WinSystemWin32::UpdateStates`). Kodi was also smooth
  in a small, constantly resized window, so it's definitely composited on this
  PC.
- **Presenting.** `rendering/dx/DeviceResources.cpp`: a flip-discard swapchain
  with 6 buffers, `SetMaximumFrameLatency(1)`, and `Present1(1, 0)` on every
  render pass. The loop (`Application::RunIteration`) therefore runs once per
  compositor tick.
- **Choosing the frame.** `CRenderManager::PrepareNextRender`
  (`cores/VideoPlayer/VideoRenderers/RenderManager.cpp`): `renderPts = clock +
  display latency`. The display latency is `(videoscreen.noofbuffers + 1) /
  refresh`, about 67 ms at 60 Hz. It shows the newest queued frame whose pts is
  due. Nothing reads presentation feedback.
- **The master clock** with sync-to-display off is QueryPerformanceCounter
  (`CVideoReferenceClock::GetTime`). Audio is corrected only when it drifts
  more than 50 ms (`maxpassthroughoffsyncduration`, `SYNC_DISCON`, one
  `DVDClock::ErrorAdjust` jump).
- **When refresh is a whole multiple of fps** (`CheckEnableClockSync`), Kodi
  phase-locks frame changes to the middle of the refresh interval.
- **With "Sync playback to display" on,** the vsync comes from a dedicated
  time-critical thread calling `IDXGIOutput::WaitForVBlank()` on Kodi's own
  monitor (`windowing/windows/VideoSyncD3D.cpp`), never from the compositor.

## 3. What mpv does
*(2026-12-24: this describes mpv's source of 2026-12-05, which is newer than
the mpv that was tested here and shipped until now. The vsync grid came on
2026-11-19 (`329c6eb61`, `2fe406569`); our build is from 2026-11-10 and doesn't
have it. The measurements in §4 are of the older one. From 0.5.0 the app ships
20261210, which has it: looked at on both PCs, not measured again.)*

- **With a flip-model swapchain,** `d3d11_get_vsync` (`video/out/d3d11/context.c`)
  reads `IDXGISwapChain::GetFrameStatistics` and reports when frames were
  displayed. `vo.c` uses that report for its presentation delay, its vsync
  grid (`update_vsync_grid`) and its delayed-frame detection
  (`update_vsync_timing_after_swap`, `vsync_skip_detection`). The measured
  interval (`estimated_vsync_interval`, the "estimated" refresh) replaces the
  OS-reported rate when it fits better (`check_estimated_display_fps`).
- **Through the compositor on the dev PC,** presents return at 160 Hz, but only
  ~45% of them reach the 60 Hz monitor, and the "displayed" timestamps follow
  that monitor. mpv concludes frames were late and drops or repeats them in
  `display-resample`. The `audio` mode also aligns presents to that grid
  ("half a vsync before the nearest vsync", per mpv's docs for
  `--video-sync`).
- **The feedback is off** when the swapchain isn't flip-model, or when
  `--d3d11-sync-interval` isn't 1. `--d3d11-flip=no` selects the copy model,
  and then `vo.c` times swaps without feedback (`have_feedback == false`).
- **On Windows, `--screen`/`--fs-screen` are indexes in `EnumDisplayMonitors`
  order** (`video/out/w32_common.c`). `--screen-name` isn't implemented there.
  `--fs-screen` defaults to `current`, which follows the window.
  `backend/app/display.py` mirrors that order to find the app's monitor.

## 4. Measurements (PresentMon 2.6.1, 30 s each, 60 Hz monitor)

| Capture | Present mode | Presents/s | Shown | Notes |
|---|---|---|---|---|
| Kodi | Composed: Flip | 160 | 45% | smooth by eye |
| mpv window (flip, display-resample) | Composed: Flip | 160 | 46% | Mistimed/Delayed climbing |
| mpv window, `--d3d11-flip=no` | Composed: Copy with GPU GDI | 160 | 44% | counters flat (~30/23 after start), ~95% of Kodi |
| mpv Kodi-style (`video-sync=audio`) | Composed: Flip | 25 | ~100% | 16 cadence breaks in 28 s |
| mpv exclusive | Hardware: Independent Flip | 60 | 100% | every frame 16.7 ms |

PresentMon sees *when* frames are presented, not *which video frame* each one
holds. At 160 presents/s it can't show the video cadence directly. mpv's
Mistimed/Delayed counters (press `i`) are the better smoothness signal there.

To repeat a capture, run this from an administrator terminal while the video
plays fullscreen:
```
PresentMon-2.6.1-x64.exe --process_name mpv.exe --output_file C:\path\mpv.csv --timed 30 --terminate_after_timed
```
Useful columns: `PresentMode`, `MsBetweenPresents`, `MsBetweenDisplayChange`
(on-screen time of the previous frame), `MsUntilDisplayed`.

Runtime experiments need no rebuild. Open mpv's console with `` ` `` and run,
for example, `set video-sync desync`, `set d3d11-flip no` (which reinitialises
video), `set interpolation no`, or `set d3d11-exclusive-fs yes` (then press `f`
twice).

## 5. Things not tried yet
- **Refresh-rate switching.** Kodi's "Adjust display refresh rate" switches,
  for example, to 24 Hz for film. That matters for 23.976 fps content, which
  has an uneven 3:2 cadence on 60 Hz. See `docs/review-2026-12-05.md` §3.2.
- **Picking the flip model** when all monitors share a refresh rate (review
  §3.1).
- **HDR content, and G-SYNC/FreeSync monitors** (review §3.4).

## HDR (v0.3.0 item 11, tested 2026-12-08 on the dev PC)

- **Windows HDR on:** mpv (gpu-next, d3d11) outputs PQ / BT.2020 at the
  display's peak (1130 nits on the dev monitor). HDR10, HDR10+ and Dolby
  Vision (profile 8 hybrid) look right; no mpv.conf on either PC.
- **Windows HDR off:** mpv tone-maps HDR to SDR (BT.709, gamma 2.2) and the
  display never enters HDR. mpv can't switch Windows HDR itself (upstream
  says it never has).
- **Switching mid-playback works:** with an HDR file playing and Windows HDR
  off, Win+Alt+B turned HDR on and mpv's output followed by itself to PQ /
  BT.2020, so no mpv restart is needed. The app still switches before the
  film starts: /play loads the file paused, decides from the first frame's
  video params, waits 1.75 s after a switch (1.5 s cut off the start), then
  plays. The first version switched at the watcher's first poll, about 2 s
  into the film, which cost a second of black and ~24 dropped frames.
- **What the app does (app/hdr.py):** like Kodi, it turns Windows HDR on for
  the display mpv plays on when the video's transfer is PQ or HLG and the
  display supports HDR with it off, and turns it off when playback ends
  (stop, end of file, next file, quit). If Windows HDR was already on, it's
  left alone. A switch a crash left on is undone at the next launch.
  Settings > Playback > HDR turns it off. Windows 11 24H2's HDR calls are
  used when Windows answers them, else the older advanced-colour calls.
  `scripts/hdr_check.py` prints what the app reads for each display and
  can switch one on and back.

## HDR on an SDR screen: low spec (v0.4.3, tested 2026-12-19 on the HTPC)

- **Symptom:** with HDR switching off, HDR and Dolby Vision titles stuttered
  on the HTPC while SDR titles were smooth. Test file: The Odyssey (2026),
  2160p hybrid Dolby Vision profile 8 + HDR10+, HEVC Main 10, 23.976 fps,
  on the HTPC's 4K **29.97 Hz** TV (VSync ratio 1.25).
- **Cause:** mpv converts HDR to SDR itself when the screen stays SDR.
  gpu-next's pass (Dolby Vision reshaping, spline tone mapping, perceptual
  gamut mapping, lanczos) took 39 ms per new frame on average (54 ms
  peak), over the 41.7 ms a frame lasts, plus 6-7 ms per redraw.
- **Tried, one at a time (mpv's console, cumulative):**
  - `hdr-compute-peak=no`: no visible change.
  - `interpolation=no`: slightly better, still choppy.
  - `apply-profile fast`: much better (about 20% short of SDR); fresh
    frames 28-44 ms depending on the scene, still over budget.
  - `video-sync=audio`, `gamut-mapping-mode=clip`: a few % each.
  - **`vo=gpu`** (the older renderer): the fix. From a clean start:
    `vo=gpu` alone still choppy (its redraws cost a full conversion, ~20
    ms); + `video-sync=audio` ~80%; + `apply-profile fast` ~93% (fresh
    24.7 ms avg, 31 ms peak); then `video-sync=display-resample` +
    `interpolation` "extremely close" to SDR (fresh 27.5 ms, blended
    13.7 ms; 5 dropped, 1 delayed since mpv started). gamut clip and
    compute-peak off made no visible difference on top.
- **What the app does (app/hdr_lowspec.py):** Settings > Playback > HDR >
  "On an SDR screen": Best quality (default, unchanged) or Low spec. With
  Low spec, an HDR video whose screen stays SDR gets `vo=gpu` + the fast
  profile while /play still has it paused; the playback mode's own timing
  (display-resample + interpolation) stays, and the watcher falls back to
  `video-sync=audio` when frames keep coming late: late frames in 5 of
  the last 8 polls (~16 s) and 15+ in total. The first 15 s, pauses, and
  5 s after an unpause or a seek don't count (the user: unpausing can
  hitch once, then plays smoothly). mpv is restarted before the next file. Dolby Vision profile 5 / 10 (no HDR10 base) keeps
  gpu-next: vo=gpu doesn't reshape and shows those green/purple.
- **Not explained yet:** highlights flashed inverted for a frame or two,
  once, while many options were stacked; it didn't come back in the
  one-at-a-time runs.
