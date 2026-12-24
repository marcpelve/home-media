"""Which mpv: the pinned one, another, or none (app/mpv_build.py, 0.5.0)."""
import hashlib
import logging
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, mpv, mpv_build
from app.main import app

REPO = Path(__file__).resolve().parents[2]


def test_the_pin_agrees_with_itself():
    pin = mpv_build.PIN
    assert pin["build"] in pin["url"] and pin["commit"] in pin["url"]
    shas = [pin["sha256"], *pin["files"].values()]
    assert all(re.fullmatch(r"[0-9a-f]{64}", s) for s in shas) and "mpv.exe" in pin["files"]


def test_the_pin_is_packaged():
    assert "mpv_pin.json" in (REPO / "backend" / "backend.spec").read_text(encoding="utf-8")


@pytest.mark.parametrize("version,same", [
    ("mpv v0.42.0-38-g" + mpv_build.PIN["commit"][:9], True),
    ("mpv v0.42.0-38-g" + mpv_build.PIN["commit"] + "ff", True),
    ("mpv v0.42.0-5-g55d3feb45", False),
    ("mpv v0.42.0", False), ("", False), (None, False),
])
def test_another_mpv_is_a_warning_in_the_log(version, same, caplog):
    with caplog.at_level(logging.INFO, "app.mpv"):
        mpv_build.log_version(version)
    assert [r.levelname for r in caplog.records] == ["INFO" if same else "WARNING"]
    assert ("built with" in caplog.text) is not same


def test_status(tmp_path, monkeypatch):
    exe = tmp_path / "mpv.exe"
    assert mpv_build.status(str(exe))["state"] == "missing"
    exe.write_bytes(b"one")
    assert mpv_build.status(str(exe))["state"] == "other"
    monkeypatch.setitem(mpv_build.PIN["files"], "mpv.exe", hashlib.sha256(b"the right").hexdigest())
    exe.write_bytes(b"the right")  # replaced while running: read again
    assert mpv_build.status(str(exe))["state"] == "pinned"


def test_the_installed_app_never_takes_another_mpv(tmp_path, monkeypatch):
    """It used to fall back to one on PATH, then C:/ai/mpv, without a word."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "home-media.exe"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    want = str(tmp_path.resolve() / "mpv.exe")
    assert config.load_config(tmp_path / "none.env").mpv_path == want
    env = tmp_path / "blank.env"
    env.write_text("MPV_PATH=\n")
    assert config.load_config(env).mpv_path == want


def test_a_missing_mpv_is_said_when_playing(tmp_path):
    with TestClient(app) as c:
        app.state.mpv = mpv.MpvClient(mpv_path=str(tmp_path / "gone" / "mpv.exe"))
        r = c.post("/play", json={"url": "https://x/y.mkv"})
        assert r.status_code == 503 and "Reinstall Home Media" in r.json()["detail"]
        assert c.get("/mpv").json()["state"] == "missing"


def test_mpv_gets_its_own_settings_folder():
    """Not the user's %APPDATA%/mpv; and not --no-config, which turns off
    mpv's shader cache too."""
    with TestClient(app):
        args = app.state.mpv.launch_args()
        folder = Path(app.state.db_path).resolve().parent / "mpv"
    assert f"--config-dir={folder}" in args and "--no-config" not in args
