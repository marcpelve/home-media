"""Starts the real pinned mpv.exe with the app's own code and options.

The tests fake mpv, so an option a newer mpv dropped, a changed property or a
script that stops working wouldn't show there. GitHub runs this on Windows on
every push and before a release (tests.yml). Smoothness and colours it can't
judge: that needs the PCs (AGENTS.md, "mpv").

Only runs on GitHub: it opens a window and writes a mpv.conf of its own to
%APPDATA%\\mpv, to see that the app's mpv ignores it.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import mpv_build  # noqa: E402
from app.hdr_lowspec import COUNTERS  # noqa: E402
from app.mpv import BASE_ARGS, PLAYBACK_MODES, MpvClient, default_mpv_path  # noqa: E402

CLIP = "av://lavfi:testsrc2=size=1280x720:rate=24:duration=60"
# Read for playback, HDR and play next; missing ones would only be logged.
PROPERTIES = ("video-params", "track-list", "chapter-list", "display-names", "osd-dimensions",
              "idle-active", "display-fps", *COUNTERS)
failed = 0


def check(name: str, ok, detail="") -> None:
    global failed
    failed += not ok
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail != "" else ""), flush=True)


def options_of(args: list[str]) -> dict[str, str]:
    pairs = (a.removeprefix("--").partition("=") for a in args)
    return {name: value or "yes" for name, _, value in pairs}


def make_files(folder: Path) -> tuple[Path, Path]:
    """A file with a subtitle file next to it, and a "video" that is really a
    playlist with that file in it."""
    real = folder / "real.wav"
    with wave.open(str(real), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000)
        w.writeframes(bytes(2 * 8000 * 20))
    (folder / "real.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    listing = folder / "film.mkv"
    listing.write_text(f"#EXTM3U\n{real}\n")
    return real, listing


def opened(client: MpvClient, file: Path) -> str | None:
    """The name of what mpv has open after being asked for *file*, or None."""
    client.play(str(file))
    return Path(client.get_property("path")).name if client.wait_loaded(timeout=5) else None


def run_mode(path: str, mode: str, config_dir: str) -> None:
    print(f"--- {mode}", flush=True)
    # A software renderer: these machines have no graphics card.
    client = MpvClient(mpv_path=path, config_dir=config_dir, socket_name=f"check-{mode}",
                       extra_args=["--ao=null", "--d3d11-warp=yes"])
    client.start(mode=mode)  # an option mpv doesn't know ends it here
    try:
        version = client.get_property("mpv-version")
        check("it's the pinned mpv", mpv_build.is_pinned_version(version), version)
        for name, want in options_of(BASE_ARGS + PLAYBACK_MODES[mode]).items():
            got = client.get_property(f"options/{name}")
            got = {True: "yes", False: "no"}.get(got, got) if isinstance(got, bool) else got
            got = ",".join(got) if isinstance(got, list) else got
            check(f"--{name}={want}", str(got) == want, got)
        check("a personal mpv.conf is ignored", client.get_property("volume") == 100,
              client.get_property("volume"))
        check("languages", client.set_track_prefs(["ja", "en"], ["en"]) == [])
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            real, listing = make_files(Path(tmp))
            check("a file loads by its path", opened(client, real) == real.name)
            check("with the subtitle file next to it", any(
                t.get("type") == "sub" and t.get("external") for t in client.get_property("track-list")))
            got = opened(client, listing)
            check("a playlist inside a video isn't followed", got is None, got or "")
        check("a notice over the video",
              client.command(["show-text", "test", 500]).get("error") == "success")
        client.play(CLIP)
        check("a file loads", client.wait_loaded())
        time.sleep(3)
        first = client.read_position()["time_pos"]
        time.sleep(1)
        second = client.read_position()["time_pos"]
        check("it plays", first is not None and second is not None and second > first, f"{first} -> {second}")
        check("it draws with gpu-next", client.get_property("current-vo") == "gpu-next",
              client.get_property("current-vo"))
        for name in PROPERTIES:
            try:
                client.get_property(name)
                ok = True
            except Exception as e:
                ok = e
            check(f"property {name}", ok is True, "" if ok is True else ok)

        # Play next's countdown (home_media.lua), through to its answer.
        client.drain_events()
        client.command(["script-message", "hm-offer", json.dumps(
            {"id": 7, "caption": "Next: S1 E2", "next": "Play next", "dismiss": "Cancel", "seconds": 1})])
        answer, until = None, time.monotonic() + 10
        while answer is None and time.monotonic() < until:
            time.sleep(0.25)
            for e in client.read_state()["events"]:
                if e.get("event") == "client-message" and e.get("args", [""])[0] == "hm-choice":
                    answer = e["args"]
        check("play next's countdown answers", answer == ["hm-choice", "7", "next", "countdown"], answer)

        # Skip intro: Enter jumps to its end. Enter only does that while the
        # button shows, which it does by itself when the intro starts.
        client.command(["script-message", "hm-skip", json.dumps(
            [{"from": 0, "to": 40, "text": "Skip intro", "show": 20}])])
        time.sleep(1)
        client.command(["keypress", "ENTER"])
        time.sleep(1.5)
        at = client.read_position()["time_pos"]
        check("skip intro jumps to its end", at is not None and 39 < at < 45, at)

        # Low spec's switch (hdr_lowspec.py).
        client.set_property("vo", "gpu")
        check("the fast profile", client.command(["apply-profile", "fast"]).get("error") == "success")
        time.sleep(2)
        check("Low spec draws with gpu", client.get_property("current-vo") == "gpu",
              client.get_property("current-vo"))
        check("still alive", client.is_alive())

        # The close button (home_media.lua): a click on it quits, one
        # elsewhere doesn't.
        size = client.get_property("osd-dimensions")
        unit = size["h"] / 1080
        client.command(["mouse", 300, 300])
        client.command(["mouse", 340, 340])
        client.command(["keypress", "MBTN_LEFT"])
        time.sleep(0.5)
        check("a click elsewhere doesn't close it", client.is_alive())
        client.command(["mouse", int(size["w"] - 70 * unit), int(70 * unit)])
        time.sleep(0.2)
        try:
            client.command(["keypress", "MBTN_LEFT"], timeout=2)
        except Exception:
            pass  # gone before it answered
        until = time.monotonic() + 5
        while client.is_alive() and time.monotonic() < until:
            time.sleep(0.1)
        check("the close button quits mpv", not client.is_alive())
    finally:
        client.stop()


def main() -> int:
    if os.name != "nt" or not os.environ.get("GITHUB_ACTIONS"):
        print(__doc__)
        return 2
    path = default_mpv_path()
    check("the file is the pinned one", mpv_build.status(path)["state"] == "pinned", path)
    personal = Path(os.environ["APPDATA"]) / "mpv" / "mpv.conf"
    personal.parent.mkdir(parents=True, exist_ok=True)
    personal.write_text("volume=37\n")
    # That it would count: the same mpv, started the way it was until 0.5.0.
    bare = MpvClient(mpv_path=path, socket_name="check-bare",
                     extra_args=["--vo=null", "--ao=null", "--access-references=yes"])
    bare.start()
    check("(without the app's folder it isn't)", bare.get_property("volume") == 37, bare.get_property("volume"))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        real, listing = make_files(Path(tmp))
        got = opened(bare, listing)
        check("(with access-references a playlist inside a video is followed)", got == real.name, got or "")
        bare.stop()

    cache = Path(os.environ["LOCALAPPDATA"]) / "mpv" / "cache"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for mode in PLAYBACK_MODES:
            try:
                run_mode(path, mode, str(Path(tmp) / "mpv"))
            except Exception as e:
                check(f"{mode} ran", False, repr(e))
    files = sum(1 for f in cache.rglob("*") if f.is_file()) if cache.exists() else 0
    check("mpv keeps its shader cache", files > 0, f"{files} files in {cache}")
    print(f"{failed} failed", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        subprocess.run(["taskkill", "/f", "/im", "mpv.exe"], capture_output=True) \
            if os.environ.get("GITHUB_ACTIONS") and os.name == "nt" else None
    sys.exit(code)
