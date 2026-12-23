"""Low spec puts Dolby Vision-only releases last (v0.4.4).

Low spec can't play Dolby Vision without an HDR10 layer (hdr_lowspec.py), so
on a PC that needs it the source list ranks them below everything else.
The Odyssey name is a real file (profile 8); the rest are written the way
release groups name them.
"""
import sqlite3

import pytest

from app import hdr_lowspec
from app.coco_driver import _parse_capabilities, is_dv_only, rank_sources
from app.hdr import HdrSwitcher
from tests.test_anime_sources import _anime_env
from tests.test_hdr import DISPLAY, FakeApi, _db, _set
from tests.test_source_cache import env, post  # noqa: F401 (env is a fixture)

DV_ONLY = [
    "Show.S01E01.2160p.ATVP.WEB-DL.DDP5.1.Atmos.DV.H.265-GRP",
    "Show S01E01 2160p WEB-DL DoVi H265 GRP",
    "Movie.2024.2160p.WEB-DL.Dolby.Vision.HEVC-GRP",
    "Movie.2024.2160p.WEB-DL.DV.P5.HEVC-GRP",
    "Movie.2024.2160p.HDRip.DV.HEVC-GRP",
]
HAS_BASE = [
    "The.Odyssey.2026.2160p.Hybrid.UHD.BluRay.REMUX.DV.HDR10+.MULTi[Ben The Men].mkv",
    "Show.S01E01.2160p.WEB-DL.DV.HDR.H.265-GRP",
    "Show.S01E01.2160p.WEB-DL.DV.HDR10Plus.H.265-GRP",
    "Movie.2024.2160p.WEB-DL.DVHDR.HEVC-GRP",
    "Movie.2024.2160p.WEB-DL.Hybrid.DV.HEVC-GRP",
    "Movie.2024.2160p.BluRay.DV.x265-GRP",
    "Movie.2024.2160p.UHD.REMUX.DV.HEVC-GRP",
    "Movie.2024.2160p.WEB-DL.DV.P8.HEVC-GRP",
    "Movie.2024.2160p.WEB-DL.HDR10.HEVC-GRP",
    "Movie.2024.1080p.WEB-DL.H264-GRP",
]


def _src(name, quality="4K", seeders=50, h=None):
    return {"hash": h or name, "quality": quality, "size": 10.0, "seeders": seeders,
            "provider": "x", "name": name, "tags": _parse_capabilities(None, name)}


@pytest.mark.parametrize("name", DV_ONLY)
def test_dolby_vision_only_names(name):
    assert is_dv_only(_src(name))


@pytest.mark.parametrize("name", HAS_BASE)
def test_names_with_an_hdr10_layer_or_no_dolby_vision(name):
    assert not is_dv_only(_src(name))


def test_dv_only_goes_below_everything_and_stays_in_the_list():
    dv, both = _src(DV_ONLY[0], seeders=900), _src(HAS_BASE[1])
    hd = _src(HAS_BASE[-1], quality="1080p", seeders=5)
    assert rank_sources([hd, dv, both])[-1] is hd
    assert rank_sources([hd, dv, both], dv_only_last=True) == [both, hd, dv]


# --- when it applies ---------------------------------------------------------

@pytest.mark.parametrize("api,switching,expected", [
    (FakeApi(supported=False), True, True),            # the HTPC's TV
    (FakeApi(), True, False),                          # would switch to HDR
    (FakeApi(), False, True),                          # could, but mustn't
    (FakeApi(enabled=True), False, False),             # Windows HDR is on
    (FakeApi(boom=True), True, True),                  # can't be read
    (None, True, True),
])
def test_stays_sdr(tmp_path, api, switching, expected):
    db = _db(tmp_path)
    if not switching:
        _set(db, "hdr_auto_switch", "")
    assert HdrSwitcher(db, api).stays_sdr(DISPLAY) is expected


def test_stays_sdr_when_the_monitor_is_unknown(tmp_path):
    assert HdrSwitcher(_db(tmp_path), FakeApi(enabled=True)).stays_sdr(None) is True


def test_best_quality_never_looks_at_the_display(tmp_path, monkeypatch):
    def boom():
        raise AssertionError("asked for the monitor")
    monkeypatch.setattr(hdr_lowspec, "app_monitor", boom)
    assert hdr_lowspec.dv_only_last(_db(tmp_path), None) is False


def _order(env, **body):  # noqa: F811
    return [s["hash"] for s in post(env, 550, media_type="movie", **body)["sources"]]


def test_sources_follow_the_setting_and_the_screen_without_a_new_scrape(
        env, tmp_path, monkeypatch):  # noqa: F811
    from unittest.mock import patch
    db = _db(tmp_path)
    api = FakeApi(supported=False)
    env["app"].state.db_path = db
    env["app"].state.hdr = HdrSwitcher(db, api)
    monkeypatch.setattr(hdr_lowspec, "app_monitor", lambda: (0, DISPLAY))
    scraped = [_src(DV_ONLY[0], h="dv"), _src(HAS_BASE[1], h="hdr"),
               _src(HAS_BASE[-1], quality="1080p", h="hd")]
    with patch("app.routers.sources.scrape", return_value=scraped) as scrape:
        assert _order(env) == ["dv", "hdr", "hd"]      # Best quality
        _set(db, "hdr_sdr_mode", "low_spec")
        assert _order(env) == ["hdr", "hd", "dv"]
        api.state.enabled = True                       # the screen shows HDR now
        assert _order(env) == ["dv", "hdr", "hd"]
        assert scrape.call_count == 1


def test_anime_keeps_its_language_order_with_low_spec_on(tmp_path):
    srcs = [_src(DV_ONLY[0], h="dv"), dict(_src("a", h="en"), tags=["English subs"]),
            _src("b", h="plain")]
    client, _, (p1, p2) = _anime_env(tmp_path, [], srcs, {"hdr_sdr_mode": "low_spec"})
    with p1, p2:
        r = client.post("/sources/1", json={"media_type": "tv", "season": 1, "episode": 1})
    assert [s["hash"] for s in r.json()["sources"]] == ["en", "plain", "dv"]
