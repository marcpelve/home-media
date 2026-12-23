"""What this backend was built from: build.json next to home-media.exe,
written by desktop/scripts/build-info.cjs. None when run from source, and for
builds before v0.4.5.

Read once, at start: a later build can replace the file while this process
is still running, and About compares this with the app's own stamp to notice
exactly that. Imports nothing from the app (logsetup uses it first).
"""

import json
import sys
from pathlib import Path


def read(folder: Path) -> dict | None:
    """Never raises: a missing or broken stamp must not stop the backend."""
    try:
        data = json.loads((folder / "build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def describe(info: dict | None) -> str:
    """For the log: "0.4.4 test v0.4.5/round-1 b0b98a3 built 2026-12-23T..."."""
    if info is None:
        return "unknown"
    parts = [info.get("version"), info.get("kind"), info.get("branch"), info.get("commit"),
             "with uncommitted changes" if info.get("changed") else "",
             f"built {info.get('built')}" if info.get("built") else ""]
    return " ".join(str(p) for p in parts if p)


BUILD = read(Path(sys.executable).parent) if getattr(sys, "frozen", False) else None
