"""The Google OAuth client Drive sign-in uses.

Releases come with one, so a new PC only needs "Connect Drive" (v0.4.5; the
client ID and secret had to be typed in on every install). It's in
drive-client.json next to home-media.exe, written while building from the
GitHub Actions secrets DRIVE_CLIENT_ID and DRIVE_CLIENT_SECRET
(desktop/scripts/build.cjs), and never in the repository. Google doesn't treat
an installed app's client secret as a secret, since anyone can read it out of
the app: it identifies the app and gives no access to anyone's Drive.

A client saved in Settings wins: tokens belong to the client they were made
with, so an install that has its own keeps working. Without either (run from
source, a build without the secrets) Settings asks for one, as before.
"""

import json
import sqlite3
import sys
from pathlib import Path


def read(folder: Path) -> tuple[str, str] | None:
    try:
        data = json.loads((folder / "drive-client.json").read_text(encoding="utf-8"))
        pair = (data["client_id"], data["client_secret"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return pair if all(isinstance(v, str) and v for v in pair) else None


BUILT_IN = read(Path(sys.executable).parent) if getattr(sys, "frozen", False) else None


def credentials(db_path: str) -> tuple[str, str] | None:
    """(client id, client secret), or None when there's none to use."""
    conn = sqlite3.connect(db_path)
    try:
        stored = dict(conn.execute(
            "SELECT key, value FROM settings WHERE key IN "
            "('drive_client_id', 'drive_client_secret')").fetchall())
    finally:
        conn.close()
    own = (stored.get("drive_client_id"), stored.get("drive_client_secret"))
    return own if all(own) else BUILT_IN
