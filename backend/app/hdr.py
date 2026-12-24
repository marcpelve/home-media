"""Switch the display to HDR for HDR videos, and back afterwards (v0.3.0 item 11).

mpv can't turn Windows HDR on: it tone-maps an HDR file down to SDR while
Windows HDR is off. Kodi switches Windows HDR on for the display it plays
on, then off again; this does the same. The user's test (2026-12-08)
showed mpv picks the change up mid-playback (its output went from gamma
2.2/BT.709 to PQ/BT.2020 when Win+Alt+B switched HDR on). /play loads the
file paused, asks the switcher once the first frame's video params are
known, and unpauses after the display has changed mode, so the 1-2 s of
black comes before the film (routers/play.py). The watcher checks once the
file plays only if /play couldn't decide, and switches back when the
session ends.

HdrSwitcher holds the policy: switch only for an HDR transfer (pq, hlg),
only a display that supports HDR and has it off, only when the setting is
on; switch back only what it switched; remember a switch in the settings
table so a crash mid-film is undone at the next launch.

WindowsDisplayApi does the switching through the documented Win32 display
config calls (user32: QueryDisplayConfig, DisplayConfigGetDeviceInfo,
DisplayConfigSetDeviceInfo). Windows 11 24H2 has HDR-specific calls
(GET_ADVANCED_COLOR_INFO_2 / SET_HDR_STATE, which Kodi uses there); older
builds use the "advanced color" calls (GET_ADVANCED_COLOR_INFO /
SET_ADVANCED_COLOR_STATE), the same ones behind the Settings toggle. The
24H2 calls are tried first and the older ones used when Windows rejects
them. Struct layouts follow wingdi.h; tests pin their sizes. Every check
is logged with the raw values Windows returned, so a wrong reading shows
up in backend.log.

Off Windows (tests, CI) there is no API and nothing is switched.
"""
from __future__ import annotations

import ctypes
import logging
import os
import sqlite3
import threading
from dataclasses import dataclass
from typing import Protocol

log = logging.getLogger("app.hdr")

HDR_TRANSFERS = {"pq", "hlg"}
SETTING = "hdr_auto_switch"            # "1" (default) or ""
MARKER = "hdr_switched_display"        # GDI name we switched on, until undone


@dataclass
class HdrState:
    supported: bool
    enabled: bool
    api: str           # "24H2" or "legacy"
    raw: int           # the bitfield Windows returned, for the log
    mode: int | None = None  # activeColorMode (24H2): 0 SDR, 1 WCG, 2 HDR


class DisplayApi(Protocol):
    def hdr_state(self, display: str) -> HdrState | None: ...
    def set_hdr(self, display: str, on: bool, api: str | None = None) -> bool: ...


# --- Win32 structures (wingdi.h) -------------------------------------------
# Fixed-width types only (c_wchar is 4 bytes off Windows), so the sizes can
# be checked anywhere.
u32 = ctypes.c_uint32


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", u32), ("HighPart", ctypes.c_int32)]


class PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [("adapterId", LUID), ("id", u32), ("modeInfoIdx", u32), ("statusFlags", u32)]


class RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", u32), ("Denominator", u32)]


class PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [("adapterId", LUID), ("id", u32), ("modeInfoIdx", u32),
                ("outputTechnology", u32), ("rotation", u32), ("scaling", u32),
                ("refreshRate", RATIONAL), ("scanLineOrdering", u32),
                ("targetAvailable", ctypes.c_int32), ("statusFlags", u32)]


class PATH_INFO(ctypes.Structure):
    _fields_ = [("sourceInfo", PATH_SOURCE_INFO), ("targetInfo", PATH_TARGET_INFO),
                ("flags", u32)]


class MODE_INFO(ctypes.Structure):
    # The 48-byte union (target/source/desktop-image mode) is never read here.
    _fields_ = [("infoType", u32), ("id", u32), ("adapterId", LUID),
                ("data", ctypes.c_ubyte * 48)]


class DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [("type", u32), ("size", u32), ("adapterId", LUID), ("id", u32)]


class SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [("header", DEVICE_INFO_HEADER), ("viewGdiDeviceName", ctypes.c_uint16 * 32)]


class GET_ADVANCED_COLOR_INFO(ctypes.Structure):
    # value bits: 0 advancedColorSupported, 1 advancedColorEnabled,
    # 2 wideColorEnforced, 3 advancedColorForceDisabled.
    _fields_ = [("header", DEVICE_INFO_HEADER), ("value", u32),
                ("colorEncoding", u32), ("bitsPerColorChannel", u32)]


class SET_ADVANCED_COLOR_STATE(ctypes.Structure):
    _fields_ = [("header", DEVICE_INFO_HEADER), ("value", u32)]  # bit 0 enableAdvancedColor


class GET_ADVANCED_COLOR_INFO_2(ctypes.Structure):
    # value bits: 0 advancedColorSupported, 1 advancedColorActive,
    # 2 reserved, 3 advancedColorLimitedByPolicy, 4 highDynamicRangeSupported,
    # 5 highDynamicRangeUserEnabled, 6 wideColorSupported,
    # 7 wideColorUserEnabled. activeColorMode: 0 SDR, 1 WCG, 2 HDR.
    _fields_ = [("header", DEVICE_INFO_HEADER), ("value", u32),
                ("colorEncoding", u32), ("bitsPerColorChannel", u32),
                ("activeColorMode", u32)]


class SET_HDR_STATE(ctypes.Structure):
    _fields_ = [("header", DEVICE_INFO_HEADER), ("value", u32)]  # bit 0 enableHdr


GET_SOURCE_NAME = 1
GET_ADVANCED_COLOR_INFO_TYPE = 9
SET_ADVANCED_COLOR_STATE_TYPE = 10
GET_ADVANCED_COLOR_INFO_2_TYPE = 15
SET_HDR_STATE_TYPE = 16
QDC_ONLY_ACTIVE_PATHS = 2
ERROR_SUCCESS = 0
ERROR_INSUFFICIENT_BUFFER = 122
COLOR_MODE_HDR = 2


class WindowsDisplayApi:
    """HDR state and switching for one display, by its GDI name
    (mpv's display-names, e.g. \\\\.\\DISPLAY1)."""

    def __init__(self):
        self._user32 = ctypes.WinDLL("user32")  # only exists on Windows

    def _paths(self) -> list:
        n_paths, n_modes = u32(), u32()
        for _ in range(3):  # the topology can change between the two calls
            rc = self._user32.GetDisplayConfigBufferSizes(
                QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), ctypes.byref(n_modes))
            if rc != ERROR_SUCCESS:
                raise OSError(rc, "GetDisplayConfigBufferSizes failed")
            paths = (PATH_INFO * n_paths.value)()
            modes = (MODE_INFO * n_modes.value)()
            rc = self._user32.QueryDisplayConfig(
                QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), paths,
                ctypes.byref(n_modes), modes, None)
            if rc == ERROR_SUCCESS:
                return list(paths[:n_paths.value])
            if rc != ERROR_INSUFFICIENT_BUFFER:
                raise OSError(rc, "QueryDisplayConfig failed")
        raise OSError(ERROR_INSUFFICIENT_BUFFER, "display topology kept changing")

    def _get(self, info) -> int:
        return self._user32.DisplayConfigGetDeviceInfo(ctypes.byref(info.header))

    def _set(self, info) -> int:
        return self._user32.DisplayConfigSetDeviceInfo(ctypes.byref(info.header))

    @staticmethod
    def _header(info, kind: int, adapter: LUID, target_id: int) -> None:
        info.header.type = kind
        info.header.size = ctypes.sizeof(info)
        info.header.adapterId = adapter
        info.header.id = target_id

    def displays(self) -> list[str]:
        """GDI names of the active displays (for scripts/hdr_check.py)."""
        out = []
        for p in self._paths():
            name = SOURCE_DEVICE_NAME()
            self._header(name, GET_SOURCE_NAME, p.sourceInfo.adapterId, p.sourceInfo.id)
            if self._get(name) == ERROR_SUCCESS:
                out.append("".join(chr(c) for c in name.viewGdiDeviceName if c))
        return out

    def _target_for(self, display: str):
        want = display.strip().lower()
        for p in self._paths():
            name = SOURCE_DEVICE_NAME()
            self._header(name, GET_SOURCE_NAME, p.sourceInfo.adapterId, p.sourceInfo.id)
            if self._get(name) != ERROR_SUCCESS:
                continue
            gdi = "".join(chr(c) for c in name.viewGdiDeviceName if c).lower()
            if gdi == want:
                return p.targetInfo
        return None

    def hdr_state(self, display: str) -> HdrState | None:
        t = self._target_for(display)
        if t is None:
            log.info("hdr: no active display named %s", display)
            return None
        info2 = GET_ADVANCED_COLOR_INFO_2()
        self._header(info2, GET_ADVANCED_COLOR_INFO_2_TYPE, t.adapterId, t.id)
        if self._get(info2) == ERROR_SUCCESS:
            v = info2.value
            return HdrState(supported=bool(v & (1 << 4)),
                            enabled=info2.activeColorMode == COLOR_MODE_HDR,
                            api="24H2", raw=v, mode=info2.activeColorMode)
        info = GET_ADVANCED_COLOR_INFO()
        self._header(info, GET_ADVANCED_COLOR_INFO_TYPE, t.adapterId, t.id)
        rc = self._get(info)
        if rc != ERROR_SUCCESS:
            log.warning("hdr: reading %s's colour state failed (%s)", display, rc)
            return None
        v = info.value
        return HdrState(supported=bool(v & 1), enabled=bool(v & 2), api="legacy", raw=v)

    def set_hdr(self, display: str, on: bool, api: str | None = None) -> bool:
        t = self._target_for(display)
        if t is None:
            return False
        if api is None:
            st = self.hdr_state(display)
            api = st.api if st else "legacy"
        if api == "24H2":
            req = SET_HDR_STATE()
            self._header(req, SET_HDR_STATE_TYPE, t.adapterId, t.id)
        else:
            req = SET_ADVANCED_COLOR_STATE()
            self._header(req, SET_ADVANCED_COLOR_STATE_TYPE, t.adapterId, t.id)
        req.value = 1 if on else 0
        rc = self._set(req)
        if rc != ERROR_SUCCESS:
            log.warning("hdr: switching %s %s failed (%s, %s api)",
                        display, "on" if on else "off", rc, api)
        return rc == ERROR_SUCCESS


def default_api() -> DisplayApi | None:
    if os.name != "nt":
        return None
    try:
        return WindowsDisplayApi()
    except (OSError, AttributeError) as e:  # AttributeError: no ctypes.WinDLL
        log.warning("hdr: display API unavailable: %s", e)
        return None


class HdrSwitcher:
    """Switch a display to HDR for an HDR video, and back."""

    def __init__(self, db_path, api: DisplayApi | None = None):
        self._db_path = str(db_path)
        self._api = api
        self._lock = threading.Lock()
        self._switched: str | None = None
        self._switched_api: str | None = None

    # -- settings table ------------------------------------------------------

    def _get(self, key: str) -> str | None:
        conn = sqlite3.connect(self._db_path)
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row[0] if row else None
        except sqlite3.Error:
            return None
        finally:
            conn.close()

    def _put(self, key: str, value: str | None) -> None:
        conn = sqlite3.connect(self._db_path)
        try:
            if value is None:
                conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                             (key, value))
            conn.commit()
        except sqlite3.Error as e:
            log.warning("hdr: couldn't record the switch: %s", e)
        finally:
            conn.close()

    def enabled(self) -> bool:
        return self._get(SETTING) != ""   # unset or "1" = on

    @property
    def switched(self) -> str | None:
        """The display this app has put in HDR, if any."""
        return self._switched

    def can_switch(self) -> bool:
        """Whether a switch is possible at all (a display API and the
        setting on), so /play only waits for the first frame when it could
        matter."""
        return self._api is not None and self.enabled()

    # -- policy ----------------------------------------------------------------

    def video_loaded(self, transfer: str | None, display: str | None) -> bool:
        """After a file loads: switch *display* to HDR when the video is HDR
        and the display supports HDR but has it off. Returns True if it
        switched. Never raises."""
        if self._api is None:
            log.info("hdr: %s video; no display API on this system", transfer)
            return False
        # Play next keeps HDR on between two episodes. Not HDR after all, or
        # on another screen: back to SDR first.
        on = self._switched
        if on and ((transfer and str(transfer).lower() not in HDR_TRANSFERS)
                   or (display and display != on)):
            self.restore()
        if not transfer or str(transfer).lower() not in HDR_TRANSFERS:
            log.info("hdr: %s video (not HDR); display left as it is", transfer)
            return False
        if not display:
            log.info("hdr: %s video, but mpv reported no display", transfer)
            return False
        if not self.enabled():
            log.info("hdr: %s video on %s; switching is off in Settings", transfer, display)
            return False
        with self._lock:
            if self._switched:
                return False  # already on for this playback
            try:
                st = self._api.hdr_state(display)
            except Exception as e:
                log.warning("hdr: reading %s failed: %s", display, e)
                return False
            if st is None:
                return False
            log.info("hdr: %s video on %s: supported=%s on=%s (%s api, raw=0x%x, mode=%s)",
                     transfer, display, st.supported, st.enabled, st.api, st.raw, st.mode)
            if not st.supported or st.enabled:
                return False  # SDR-only display, or Windows HDR already on: leave it
            try:
                ok = self._api.set_hdr(display, True, st.api)
            except Exception as e:
                log.warning("hdr: switching %s on failed: %s", display, e)
                return False
            if ok:
                self._switched, self._switched_api = display, st.api
                self._put(MARKER, f"{st.api}|{display}")
                log.info("hdr: switched %s to HDR", display)
            return ok

    def stays_sdr(self, display: str | None) -> bool:
        """Whether an HDR video on *display* would be shown in SDR: HDR is
        off there and we can't, or mustn't, switch it on. True when that
        can't be read, as hdr_lowspec treats it. Never raises."""
        if self._api is None or not display:
            return True
        try:
            st = self._api.hdr_state(display)
        except Exception as e:
            log.warning("hdr: reading %s failed: %s", display, e)
            return True
        if st is None:
            return True
        return not (st.enabled or (st.supported and self.enabled()))

    def output_hdr(self, display: str | None) -> bool | None:
        """Whether *display* is in HDR now (switched by us, or Windows HDR
        on already); None when that can't be read. For hdr_lowspec, which
        only applies when the screen stays SDR. Never raises."""
        with self._lock:
            if self._switched and (display is None or display == self._switched):
                return True
        if self._api is None or not display:
            return None
        try:
            st = self._api.hdr_state(display)
        except Exception as e:
            log.warning("hdr: reading %s failed: %s", display, e)
            return None
        return None if st is None else bool(st.enabled)

    def restore(self) -> None:
        """Switch back what video_loaded switched on. Never raises."""
        with self._lock:
            display, api = self._switched, self._switched_api
            if not display:
                return
            self._switched = self._switched_api = None
        self._off(display, api)

    def recover(self) -> None:
        """At startup: undo a switch left on by a crash mid-playback."""
        marker = self._get(MARKER)
        if not marker:
            return
        api, _, display = marker.partition("|")
        log.info("hdr: %s was left in HDR by the last run; switching it back", display)
        self._off(display, api or None)

    def _off(self, display: str, api: str | None) -> None:
        if self._api is not None:
            try:
                if self._api.set_hdr(display, False, api):
                    log.info("hdr: switched %s back to SDR", display)
            except Exception as e:
                log.warning("hdr: switching %s back failed: %s", display, e)
        self._put(MARKER, None)
