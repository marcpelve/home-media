"""What changed in mpv since the build we ship, in the parts our playback
depends on. mpv-news.yml runs it once a month and puts the result in an issue.

    python scripts/mpv_news.py <mpv git clone> <newest build's file name>

Prints the issue's text, or nothing when no commit touches those parts.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

PIN = json.loads((Path(__file__).resolve().parents[1] / "backend" / "app" / "mpv_pin.json")
                 .read_text(encoding="utf-8"))

# (what it is for us, mpv's files, what to test when it changed)
AREAS = [
    ("Frame timing", ["video/out/vo.c", "player/video.c", "video/out/d3d11", "osdep/timer-win32.c"],
     "both playback modes, and lip sync"),
    ("Fullscreen and the window", ["video/out/w32_common.c", "video/out/win32"],
     "going to fullscreen and back, on both screens"),
    ("Picture and HDR", ["video/out/vo_gpu_next.c", "video/out/gpu_next", "video/out/vo_gpu.c", "video/out/gpu"],
     "HDR with switching on, off, and Low spec"),
    ("Hardware decoding", ["video/decode", "video/out/d3d11/hwdec_d3d11va.c", "video/d3d.c"],
     "4K HEVC and Dolby Vision"),
    ("The pipe and scripts", ["input/ipc-win.c", "input/ipc.c", "player/lua.c", "player/lua/defaults.lua",
                              "player/command.c", "player/client.c"],
     "play next's buttons; the player check on GitHub covers most of it"),
    ("Sound", ["audio/out/ao_wasapi.c", "audio/out/ao_wasapi_utils.c", "player/audio.c"],
     "sound through the receiver"),
    ("Options and defaults", ["DOCS/interface-changes", "etc/builtin.conf"],
     "our options in backend/app/mpv.py"),
]
MAX = 25


def git(clone: str, *args: str) -> str:
    return subprocess.run(["git", "-C", clone, *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def report(clone: str, name: str) -> str:
    m = re.fullmatch(r"mpv-x86_64-(\d{8})-git-([0-9a-f]{7,40})\.7z", name)
    if not m:
        raise SystemExit(f"not a build's file name: {name!r}")
    build, commit = m.groups()
    since = f"{PIN['commit']}..{commit}"
    parts = []
    for title, files, test in AREAS:
        lines = git(clone, "log", "--no-merges", "--format=%h %cs %s", since, "--", *files).splitlines()
        if not lines:
            continue
        shown = [f"- [`{sha}`](https://github.com/mpv-player/mpv/commit/{sha}) {day} "
                 # Never a mention or a link to something else on GitHub.
                 f"`{text.replace('`', chr(39))}`" for sha, day, text in (x.split(" ", 2) for x in lines[:MAX])]
        if len(lines) > MAX:
            shown.append(f"- and {len(lines) - MAX} more")
        parts.append(f"### {title} ({len(lines)})\nIf we update, test {test}.\n\n" + "\n".join(shown))
    if not parts:
        return ""
    total = git(clone, "rev-list", "--count", "--no-merges", since).strip()
    return (f"We ship mpv **{PIN['build']}** (`{PIN['commit']}`). The newest build is **{build}** (`{commit}`), "
            f"{total} commits later. These touch parts our playback depends on.\n\n"
            "Nothing changes in the app by itself. To try a newer mpv, change `backend/app/mpv_pin.json` on a "
            "branch (AGENTS.md, \"mpv\"). This list is kept up to date every month until then, with a comment when it "
            "changed; if it's closed, the next check opens a new one.\n\n" + "\n\n".join(parts) + "\n")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    sys.stdout.reconfigure(encoding="utf-8")
    print(report(sys.argv[1], sys.argv[2]), end="")
