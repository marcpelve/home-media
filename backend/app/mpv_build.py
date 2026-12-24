"""Which mpv this version of the app was built with (mpv_pin.json, also read
by desktop/scripts/mpv.cjs, which bundles it), and whether it's the one here.

mpv's defaults and frame timing change between builds, and our playback
options are tuned against one of them. Another mpv still plays, maybe worse,
with nothing to show for it, so it's logged and shown in Settings > About.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from pathlib import Path

log = logging.getLogger("app.mpv")

PIN: dict = json.loads((Path(__file__).resolve().parent / "mpv_pin.json")
                       .read_text(encoding="utf-8"))
PINNED = f"{PIN['build']} ({PIN['commit']})"

# The last file hashed: (path, size, mtime) -> sha256. mpv.exe is 120 MB.
_hashed: tuple[tuple, str] | None = None
_hash_lock = threading.Lock()


def is_pinned_version(version: str | None) -> bool:
    """mpv's own mpv-version, e.g. "mpv v0.42.0-38-gbcde6b93c"."""
    m = re.search(r"-g([0-9a-f]{7,})", version or "")
    return bool(m) and (PIN["commit"].startswith(m[1]) or m[1].startswith(PIN["commit"]))


def log_version(version: str | None) -> None:
    if is_pinned_version(version):
        log.info("mpv version: %s", version)
    else:
        log.warning("mpv version: %s, not the one this version of Home Media was "
                    "built with, %s: playback may differ", version, PINNED)


def _sha256(path: str) -> str:
    global _hashed
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime_ns)
    with _hash_lock:
        if _hashed is None or _hashed[0] != key:
            with open(path, "rb") as f:
                _hashed = (key, hashlib.file_digest(f, "sha256").hexdigest())
        return _hashed[1]


def status(path: str) -> dict:
    """For About: state is "pinned", "other" or "missing"."""
    out = {"path": path, "build": PIN["build"], "commit": PIN["commit"]}
    try:
        state = "pinned" if _sha256(path) == PIN["files"]["mpv.exe"] else "other"
    except OSError:
        state = "missing"
    return {**out, "state": state}
