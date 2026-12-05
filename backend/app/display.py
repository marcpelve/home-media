"""Which monitor the Home Media window is on, as an mpv --screen index.

mpv on Windows numbers screens in EnumDisplayMonitors order and ignores
--screen-name, so we enumerate monitors the same way and return the index of
the one holding the app window. That way mpv opens on the display the user is
looking at instead of always on the primary.

The app window is found by owner process first (the Tauri shell, desktop.exe,
is the backend's parent in the installed app), then by window title (dev runs,
where uvicorn is started by hand and the shell reuses it). If neither turns up,
None is returned and mpv keeps its default (the primary display).

Everything here is best-effort: any failure is logged and yields None, so a
display-lookup problem can never stop playback. Non-Windows returns None.
"""

from __future__ import annotations

import logging
import os
import sys

log = logging.getLogger("app.display")

APP_WINDOW_TITLE = "Home Media"


def app_screen_index() -> int | None:
    """mpv --screen index of the monitor showing the app window, or None."""
    if sys.platform != "win32":
        return None
    try:
        return _app_screen_index_win32()
    except Exception as e:  # never let this break playback
        log.warning("could not work out the app's monitor: %s", e)
        return None


def _app_screen_index_win32() -> int | None:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                     wintypes.LPARAM)
    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
        ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC,
                                           ctypes.POINTER(wintypes.RECT),
                                           MONITORENUMPROC, wintypes.LPARAM]

    MONITOR_DEFAULTTONULL = 0

    def usable(hwnd) -> bool:
        return bool(user32.IsWindowVisible(hwnd)) and not user32.IsIconic(hwnd)

    # 1. A visible top-level window owned by our parent process (desktop.exe).
    parent_pid = os.getppid()
    found: list = []

    @WNDENUMPROC
    def on_window(hwnd, _lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == parent_pid and usable(hwnd):
            found.append(hwnd)
            return False  # EnumWindows goes top of z-order first
        return True

    user32.EnumWindows(on_window, 0)
    hwnd = found[0] if found else None

    # 2. Dev runs: the shell isn't our parent, so look it up by title.
    if hwnd is None:
        h = user32.FindWindowW(None, APP_WINDOW_TITLE)
        if h and usable(h):
            hwnd = h
    if hwnd is None:
        log.info("app window not found; mpv will use its default screen")
        return None

    target = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONULL)
    if not target:
        return None

    monitors: list[int] = []

    @MONITORENUMPROC
    def on_monitor(hmon, _hdc, _rect, _lparam):
        monitors.append(hmon)
        return True

    user32.EnumDisplayMonitors(None, None, on_monitor, 0)
    try:
        index = monitors.index(target)
    except ValueError:
        return None
    log.info("app window is on monitor %d of %d", index, len(monitors))
    return index
