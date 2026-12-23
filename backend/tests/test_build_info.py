"""The build stamp next to home-media.exe (v0.4.5)."""

import json

import pytest
from fastapi.testclient import TestClient

from app import build_info
from app.main import app

STAMP = {"version": "0.4.4", "kind": "test", "branch": "v0.4.5/round-1", "commit": "b0b98a3",
         "changed": False, "built": "2026-12-23T06:57:04.000Z"}


def test_reads_the_stamp(tmp_path):
    (tmp_path / "build.json").write_text(json.dumps(STAMP) + "\n", encoding="utf-8")
    assert build_info.read(tmp_path) == STAMP


@pytest.mark.parametrize("content", [None, b"", b"{", b"[1]", b"\xff\xfe"])
def test_a_missing_or_broken_stamp_is_none(tmp_path, content):
    if content is not None:
        (tmp_path / "build.json").write_bytes(content)
    assert build_info.read(tmp_path) is None


def test_the_log_line():
    assert build_info.describe(STAMP) == \
        "0.4.4 test v0.4.5/round-1 b0b98a3 built 2026-12-23T06:57:04.000Z"
    assert build_info.describe(dict(STAMP, kind="release", branch="", changed=True)) == \
        "0.4.4 release b0b98a3 with uncommitted changes built 2026-12-23T06:57:04.000Z"
    assert build_info.describe(None) == "unknown"


def test_health_reports_the_stamp(monkeypatch):
    assert TestClient(app).get("/health").json()["build"] is None  # run from source
    monkeypatch.setattr(build_info, "BUILD", STAMP)
    assert TestClient(app).get("/health").json()["build"] == STAMP
