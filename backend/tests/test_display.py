"""Tests for app.display (the Win32 lookup itself is exercised on Windows)."""

from app import display


def test_non_windows_returns_none(monkeypatch):
    monkeypatch.setattr(display.sys, "platform", "linux")
    assert display.app_screen_index() is None


def test_lookup_failure_returns_none(monkeypatch):
    monkeypatch.setattr(display.sys, "platform", "win32")

    def boom():
        raise OSError("no user32")

    monkeypatch.setattr(display, "_app_monitor_win32", boom)
    assert display.app_screen_index() is None
    assert display.app_monitor() == (None, None)


def test_real_lookup_does_not_raise():
    # On Windows this runs the real Win32 path; elsewhere it returns None.
    result = display.app_screen_index()
    assert result is None or (isinstance(result, int) and result >= 0)
