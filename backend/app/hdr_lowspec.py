"""Low spec HDR: lighter mpv settings for an HDR video on an SDR screen (v0.4.3).

With the screen left in SDR (HDR switching off, a display without HDR, or
a switch that didn't happen), mpv converts HDR to SDR itself. With the
default renderer (vo=gpu-next) that conversion is too heavy for the HTPC:
Dolby Vision reshaping plus tone mapping took 39-48 ms per new frame on its
4K30 TV, over the 41.7 ms a 24 fps frame lasts, so HDR titles stuttered
while SDR ones were smooth. The user's runtime tests (round 1 testing,
2026-12-19, mpv's console on the HTPC) found what fixes it:

- vo=gpu, the older renderer: much cheaper tone mapping, ~23 ms per frame.
- the built-in "fast" profile (bilinear scaling, no peak detection): the
  second big step down.
- display-synced timing with interpolation stays (the playback mode's own
  options): at 30 Hz there is room for it, and it smooths the 24-on-30
  cadence. video-sync=audio is the fallback when frames start coming late
  (FallbackWatch), which always fits but judders a little.

gamut-mapping-mode=clip and hdr-compute-peak=no made no visible difference
(the fast profile already turns peak detection off), so they aren't used.

Off by default ("Best quality" = the previous behaviour); Settings >
Playback > HDR > "On an SDR screen" turns it on per PC (settings don't
sync, so the dev PC keeps gpu-next).

Not for Dolby Vision without an HDR10/HLG base layer (profile 5, and
profile 10 whose base can't be told apart here): vo=gpu doesn't do Dolby
Vision's reshaping and shows those green/purple. Those keep gpu-next, and
still stutter on a slow PC, so the source list puts them last instead
(dv_only_last, v0.4.4) and Play picks something else.

mpv only reads these settings for the file being played; MpvClient restarts
mpv before the next /play (mark_needs_fresh_start), so nothing carries over
to an SDR title or an HDR title shown in HDR.
"""
from __future__ import annotations

import logging
import sqlite3
import time

from app.display import app_monitor
from app.hdr import HDR_TRANSFERS

log = logging.getLogger("app.hdr")

SETTING = "hdr_sdr_mode"
QUALITY = "quality"
LOW_SPEC = "low_spec"
MODES = {QUALITY, LOW_SPEC}

# Dolby Vision profiles with no HDR10/HLG base layer for vo=gpu to show.
NO_BASE_LAYER_PROFILES = {5, 10}


def enabled(db_path) -> bool:
    """Whether "Low spec" is chosen in Settings. Never raises."""
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (SETTING,)).fetchone()
        return bool(row) and row[0] == LOW_SPEC
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def dv_only_last(db_path, hdr) -> bool:
    """Whether the source list should put Dolby Vision-only releases last
    (coco_driver.rank_sources): Low spec is chosen and the app's screen
    would stay SDR. On a screen that shows HDR they play as before."""
    if not enabled(db_path):
        return False
    return hdr is None or hdr.stays_sdr(app_monitor()[1])


def _dv_profile(client) -> int | None:
    """The video track's Dolby Vision profile, None when the file has none
    or the container doesn't say."""
    try:
        val = client.get_property("current-tracks/video/dolby-vision-profile")
    except Exception:
        return None
    try:
        return int(val) if val is not None else None
    except (TypeError, ValueError):
        return None


def maybe_apply(client, hdr, transfer: str | None, display: str | None,
                switched: bool) -> bool:
    """With the file loaded (paused before start, or just playing): switch
    mpv to the low spec settings when the video is HDR and the screen stays
    SDR. The caller checks the setting. Returns True when applied. Never
    raises: playback goes on with the default settings if anything fails."""
    if not transfer or str(transfer).lower() not in HDR_TRANSFERS:
        return False
    if switched:
        log.info("hdr low spec: display switched to HDR; not needed")
        return False
    try:
        out_hdr = hdr.output_hdr(display) if hdr is not None else None
    except Exception:
        out_hdr = None
    if out_hdr:
        log.info("hdr low spec: %s is already in HDR; not needed", display)
        return False
    profile = _dv_profile(client)
    if profile in NO_BASE_LAYER_PROFILES:
        log.info("hdr low spec: Dolby Vision profile %s has no HDR10 base; "
                 "keeping the default renderer", profile)
        return False
    try:
        client.set_property("vo", "gpu")
    except Exception as e:
        log.warning("hdr low spec: mpv refused vo=gpu (%s); default settings kept", e)
        return False
    # From here mpv no longer matches its launch options: restart it before
    # the next file, whatever happens below.
    client.mark_needs_fresh_start("hdr low spec")
    try:
        client.command(["apply-profile", "fast"])
    except Exception as e:
        log.warning("hdr low spec: the fast profile failed (%s); vo=gpu only", e)
    log.info("hdr low spec: %s video on an SDR screen (Dolby Vision profile %s): "
             "vo=gpu + fast profile", transfer, profile)
    return True


# mpv's late-frame counters (both grow when rendering can't keep up).
COUNTERS = ("frame-drop-count", "vo-delayed-frame-count")


class FallbackWatch:
    """Switch a low spec file to video-sync=audio when frames keep coming late.

    Fed mpv's late-frame total on every watcher poll (every 2 s), with
    whether it's paused and the position. A GPU that can't keep up is late
    on nearly every poll; a one-off hitch isn't, so it takes both:
    - late frames in BAD_POLLS of the last WINDOW_POLLS polls (~16 s), and
    - MIN_LATE late frames in that window.
    The user's point (2026-12-19): the renderer switch, unpausing and
    seeking can each cause a hitch that corrects itself straight away, so
    none of those may count. The first GRACE_S of the file are ignored,
    nothing counts while paused, and after an unpause or a seek the next
    SETTLE_S are ignored and the window starts over.
    """

    GRACE_S = 15.0
    SETTLE_S = 5.0
    WINDOW_POLLS = 8
    BAD_POLLS = 5
    MIN_LATE = 15
    # A position change this far from the time that passed is a seek.
    SEEK_JUMP_S = 3.0

    def __init__(self, now=time.monotonic):
        self._now = now
        self._quiet_until = now() + self.GRACE_S
        self._deltas: list[int] = []
        self._prev_late: int | None = None
        self._paused = False
        self._last: tuple[float, float] | None = None  # (clock, position)
        self.done = False

    def _restart(self, t: float) -> None:
        self._quiet_until = max(self._quiet_until, t + self.SETTLE_S)
        self._deltas.clear()
        self._prev_late = None

    def update(self, late_total: int, paused: bool = False,
               time_pos: float | None = None) -> bool:
        """True once, when it's time to fall back."""
        if self.done:
            return False
        t = self._now()
        if paused:
            self._paused, self._last = True, None
            self._deltas.clear()
            self._prev_late = None
            return False
        if self._paused:  # just unpaused
            self._paused = False
            self._restart(t)
        if time_pos is not None and self._last is not None:
            last_t, last_pos = self._last
            if abs((time_pos - last_pos) - (t - last_t)) > self.SEEK_JUMP_S:
                self._restart(t)
        self._last = (t, time_pos) if time_pos is not None else None
        if t < self._quiet_until or self._prev_late is None:
            self._prev_late = late_total
            return False
        delta = max(0, late_total - self._prev_late)
        self._prev_late = late_total
        self._deltas.append(delta)
        del self._deltas[:-self.WINDOW_POLLS]
        bad = sum(1 for d in self._deltas if d > 0)
        if bad >= self.BAD_POLLS and sum(self._deltas) >= self.MIN_LATE:
            self.done = True
            return True
        return False

    def summary(self) -> str:
        return (f"{sum(self._deltas)} late frames in {len(self._deltas)} checks "
                f"({sum(1 for d in self._deltas if d > 0)} with late frames)")


def late_frames(client) -> int | None:
    """frame-drop-count + vo-delayed-frame-count, None if mpv didn't answer."""
    total = 0
    for name in COUNTERS:
        try:
            total += int(client.get_property(name) or 0)
        except Exception:
            return None
    return total


def fall_back(client, late_in_window: str) -> None:
    try:
        client.set_property("video-sync", "audio")
        log.info("hdr low spec: %s; switched to video-sync=audio for this file",
                 late_in_window)
    except Exception as e:
        log.warning("hdr low spec: couldn't switch to video-sync=audio: %s", e)
