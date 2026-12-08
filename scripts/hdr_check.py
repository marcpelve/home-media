"""Check what Home Media reads about each display's HDR state (v0.3.0 item 11).

Prints, for every active display, what the backend's HDR switcher sees:
whether it supports HDR, whether HDR is on, which Windows API answered
(24H2 or legacy) and the raw value. With --toggle it switches one display
to HDR, waits, and switches it back (only if it was off), which is exactly
what playback of an HDR file will do.

From the repo root on the PC (Home Media can stay closed):

  C:\\ai\\repos\\home-media\\backend\\.venv\\Scripts\\python scripts\\hdr_check.py
  C:\\ai\\repos\\home-media\\backend\\.venv\\Scripts\\python scripts\\hdr_check.py --toggle DISPLAY1

Windows only. Changes nothing without --toggle.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.hdr import default_api  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--toggle", metavar="DISPLAYn", help="switch this display to HDR and back")
    ap.add_argument("--seconds", type=float, default=8.0, help="how long to stay in HDR")
    args = ap.parse_args()
    api = default_api()
    if api is None:
        print("No display API here (this only works on Windows).")
        return 1
    names = api.displays()
    if not names:
        print("No active displays found.")
        return 1
    for name in names:
        st = api.hdr_state(name)
        if st is None:
            print(f"{name}: couldn't read its colour state")
            continue
        print(f"{name}: HDR supported={st.supported}  HDR on={st.enabled}  "
              f"api={st.api}  raw=0x{st.raw:x}  activeColorMode={st.mode}")
    if not args.toggle:
        return 0
    want = args.toggle if args.toggle.startswith("\\\\") else "\\\\.\\" + args.toggle
    st = api.hdr_state(want)
    if st is None or not st.supported:
        print(f"{want}: not found, or no HDR support.")
        return 1
    if st.enabled:
        print(f"{want}: HDR is already on; the app would leave it alone. Nothing to do.")
        return 0
    print(f"Switching {want} to HDR for {args.seconds:.0f} s ({st.api} api)...")
    if not api.set_hdr(want, True, st.api):
        print("Windows refused the switch. See the error above.")
        return 1
    time.sleep(1.5)
    after = api.hdr_state(want)
    print(f"  now: HDR on={after.enabled if after else '?'}")
    time.sleep(max(0.0, args.seconds - 1.5))
    ok = api.set_hdr(want, False, st.api)
    time.sleep(1.5)
    after = api.hdr_state(want)
    print(f"Switched back: {'ok' if ok else 'FAILED'}, HDR on={after.enabled if after else '?'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
