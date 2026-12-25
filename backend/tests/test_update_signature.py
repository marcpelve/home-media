"""desktop/scripts/check-signature.cjs: the last check before a release.

release.yml publishes nothing unless it accepts the signed installer, so it must
say no where the installed app would. The sample was signed with
`tauri signer sign --app-version 9.9.9` and a key made for this test only.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

DESKTOP = Path(__file__).resolve().parents[2] / "desktop"
CONF = DESKTOP / "src-tauri" / "tauri.conf.json"

DATA = b"a small installer\n"
PUBKEY = (
    "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDczQjVFRTVEQzk0QURCMkYKUldRdjIwckpY"
    "ZTYxYzg0YnVIYzhhNHkyZkVMUkE5K0cyQ1pvNTFrdXVpVVBNM24vY0tPeHloclMK"
)
SIG = (
    "dW50cnVzdGVkIGNvbW1lbnQ6IHNpZ25hdHVyZSBmcm9tIHRhdXJpIHNlY3JldCBrZXkKUlVRdjIwckpYZTYxY3lx"
    "M2N5bUxmY3JRZmFLRzMvbS8wb3hhd1lFSitDaVJiQi9ERjZOTkRNaEtQWHo2RXJuSjBNYWk5SEdXellRbHlDNjl1"
    "Y2JGYk11L3MxaGNZck9ZY2dJPQp0cnVzdGVkIGNvbW1lbnQ6IHRpbWVzdGFtcDoxNzk4MTYzOTQ3CWZpbGU6cy5l"
    "eGUJdmVyc2lvbjo5LjkuOQo0UCtWMnpEYVdwL25JY3ZYNEpCdzZBMndCaUFpTXhoU1VQc0xzNU13emg3dlFub254"
    "bnhsV2pXR2hQdzhpOGFucURlVksxTlJSaVJKenFIWGJrT0RDUT09Cg=="
)

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs Node")


def check(*args):
    r = subprocess.run(["node", str(DESKTOP / "scripts" / "check-signature.cjs"), *map(str, args)],
                       capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout + r.stderr


@pytest.fixture
def signed(tmp_path):
    (tmp_path / "setup.exe").write_bytes(DATA)
    (tmp_path / "setup.exe.sig").write_text(SIG)
    (tmp_path / "conf.json").write_text(json.dumps({"plugins": {"updater": {"pubkey": PUBKEY}}}))
    return tmp_path


def test_accepts_what_the_app_accepts(signed):
    code, out = check(signed / "conf.json", signed / "setup.exe", "9.9.9")
    assert code == 0 and "signature OK" in out


def test_another_key_is_refused(signed):
    """The mistake it is there for: the new key used one release too early."""
    code, out = check(CONF, signed / "setup.exe", "9.9.9")
    assert code == 1 and "they would refuse this update" in out


def test_a_changed_file_is_refused(signed):
    (signed / "setup.exe").write_bytes(DATA + b"x")
    code, out = check(signed / "conf.json", signed / "setup.exe", "9.9.9")
    assert code == 1 and "does not fit" in out


def test_another_version_is_refused(signed):
    code, out = check(signed / "conf.json", signed / "setup.exe", "9.9.8")
    assert code == 1 and "signed for version 9.9.9" in out


def test_our_public_key_is_a_key():
    """A mangled one would ship an app that can never update itself again."""
    code, out = check(CONF)
    assert code == 0, out
