"""Cocoscrapers driver: builds the data dict, calls all enabled sources,
aggregates results, dedupes by hash, and ranks by quality/seeders/size.

Synchronous (urllib-based); call from a thread via asyncio.to_thread().
"""

from __future__ import annotations

import re
import sys
import threading
import warnings
import logging
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

# Make cocoscrapers importable as a top-level package before importing it.
# When packaged (PyInstaller) the vendored package is bundled as a top-level
# module in the extraction dir, so point there.
if getattr(sys, "frozen", False):
    _COCO_DIR = sys._MEIPASS  # type: ignore[attr-defined]
else:
    _COCO_DIR = str(Path(__file__).resolve().parent / "coco")
if _COCO_DIR not in sys.path:
    sys.path.insert(0, _COCO_DIR)

from app.coco.kodi_stub import install as _install_kodi_stub


def _quiet_cocoscrapers_warnings() -> None:
    """Ignore the SyntaxWarnings Python 3.12+ gives for Cocoscrapers'
    invalid escapes (yourbittorrent.py `re.sub('\\s*in.*', ...)`). The
    providers are compiled from the bundled .py files at runtime, and stderr
    goes to backend.log at ERROR: 24 alarming lines on the dev PC in one day
    (review 2026-12-09 §5). Cocoscrapers is read-only, so the files stay as
    they are. A compiler warning's module is its file path, hence the regex.
    """
    warnings.filterwarnings("ignore", category=SyntaxWarning, module=r".*cocoscrapers.*")


_quiet_cocoscrapers_warnings()
_install_kodi_stub()

import cocoscrapers  # noqa: E402  (must follow kodi_stub install)

_QUALITY_RANK = {"4K": 5, "1080p": 4, "720p": 3, "SD": 2, "CAM": 1, "SCR": 0}

_SIZE_RE = re.compile(r"([\d.]+)\s*GB", re.I)


def build_movie_data(
    title: str,
    year: str,
    imdb: str,
    aliases: list[str] | None = None,
) -> dict:
    """Build the data dict Cocoscrapers expects for a movie."""
    return {
        "title": title,
        "year": year,
        "imdb": imdb,
        "aliases": aliases or [],
    }


def build_tv_data(
    show_title: str,
    year: str,
    imdb: str,
    season: int,
    episode: int,
    episode_title: str = "",
    aliases: list[str] | None = None,
) -> dict:
    """Build the data dict Cocoscrapers expects for a TV episode."""
    return {
        "tvshowtitle": show_title,
        "title": episode_title,
        "year": year,
        "imdb": imdb,
        "season": str(season),
        "episode": str(episode),
        "aliases": aliases or [],
    }


def _quality_rank(quality: str) -> int:
    return _QUALITY_RANK.get(quality, 0)


def _parse_capabilities(name_info: str, name: str) -> list[str]:
    """Extract Kodi/umbrella-style capability tags from a release name.

    `name_info` is Cocoscrapers' cleaned, dot-separated, lowercase form
    (e.g. ".2160p.bluray.x265.10bit.sdr.dts.hd.ma.5.1"); fall back to the raw
    `name` when it is absent. Tags are returned in a fixed display order that
    mirrors the ranking priority - HDR and audio lead the row, with the codec
    and source/container tags kept near the end, so a 4K BluRay DV/HDR/Atmos
    release reads "Dolby Vision HDR 10-bit Atmos HEVC BluRay" rather than
    "BluRay ... Atmos HEVC".
    """
    raw = (name_info or name or "").lower()
    tokens = set(re.split(r"[^a-z0-9]+", raw))
    tags: list[str] = []
    # HDR
    # "Dolby Vision" appears as the fused/abbrev token in cleaned names and as
    # the two tokens "dolby" + "vision" in raw dotted names - catch both.
    if tokens & {"dovi", "dv", "dvhdr", "dolbyvision"} or ({"dolby", "vision"} <= tokens):
        tags.append("Dolby Vision")
    if tokens & {"hdr10", "hdr10plus"}:
        tags.append("HDR10")
    elif "hdr" in tokens:
        tags.append("HDR")
    if "hlg" in tokens:
        tags.append("HLG")
    # bit depth
    if "10bit" in tokens:
        tags.append("10-bit")
    # audio
    if "atmos" in tokens:
        tags.append("Atmos")
    if "truehd" in tokens:
        tags.append("TrueHD")
    if "ddp" in tokens:
        tags.append("DD+")
    elif "dd" in tokens:
        tags.append("DD")
    if "dts" in tokens:
        tags.append("DTS")
    # codec (kept near the end, just before the source/container tag)
    if tokens & {"x265", "hevc"}:
        tags.append("HEVC")
    elif tokens & {"x264", "h264"}:
        tags.append("H.264")
    elif "av1" in tokens:
        tags.append("AV1")
    # source / container (kept last so the HDR/audio tags that drive the sort
    # lead the row)
    if tokens & {"bluray", "brrip", "bdrip"}:
        tags.append("BluRay")
    elif "remux" in tokens:
        tags.append("Remux")
    elif tokens & {"web", "webdl", "webm"}:
        tags.append("Web")
    elif "hdtv" in tokens:
        tags.append("HDTV")
    return tags


def _cap_tier(tags):
    """Sort rank for a source's HDR capability: Dolby Vision (0) beats any
    other HDR flavor (1), which beats no HDR (2). Used to order DV/HDR
    releases ahead of the rest within each quality tier."""
    if "Dolby Vision" in tags:
        return 0
    if {"HDR", "HDR10", "HLG"} & set(tags):
        return 1
    return 2


# Name tokens that say a Dolby Vision release also has a normal picture
# underneath (an HDR10/HLG/SDR base layer), or that it is profile 7/8.
_DV_BASE_TOKENS = {"hdr", "hdr10", "hdr10p", "hdr10plus", "dvhdr", "dovihdr", "hlg", "sdr",
                   "hybrid", "p7", "p8", "dvp7", "dvp8"}
_DV_ONLY_TOKENS = {"p5", "dvp5"}


def is_dv_only(source: dict) -> bool:
    """Whether a release looks like Dolby Vision with no HDR10 layer
    (profile 5), going by its name: tagged Dolby Vision and nothing says
    there is a base layer. Discs always have one (profile 7), so a BluRay or
    remux doesn't count. A guess: streaming rips that only say "DV" are
    nearly always profile 5, and one that isn't only loses its place."""
    tags = set(source.get("tags") or [])
    if "Dolby Vision" not in tags:
        return False
    tokens = set(re.split(r"[^a-z0-9]+", (source.get("name") or "").lower()))
    if tokens & _DV_ONLY_TOKENS:
        return True
    if tags & {"HDR", "HDR10", "HLG", "BluRay", "Remux"}:
        return False
    return not tokens & (_DV_BASE_TOKENS | {"bluray", "bdremux", "remux"})


def _size_gb(size_str) -> float:
    # Cocoscrapers' providers give a number of GB; "1.50 GB" strings too.
    if isinstance(size_str, (int, float)):
        return float(size_str)
    m = _SIZE_RE.search(str(size_str or ""))
    return float(m.group(1)) if m else 0.0


def _as_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _scrape_source(name: str, source_class, data: dict) -> list[tuple[str, dict]]:
    """Run one scraper in a worker thread; return (provider, raw) pairs.

    Each scraper is a blocking urllib call, so running them in a thread pool
    turns the sum of their latencies into the max.
    """
    try:
        instance = source_class()
        results = instance.sources(data, {})
    except Exception:
        return []
    return [(name, r) for r in (results or []) if isinstance(r, dict) and r.get("hash")]


# Minimum quality rank to surface (1080p and up). Lower tiers (720p, SD, CAM,
# SCR) are dropped - sub-1080p content is never wanted.
MIN_QUALITY_RANK = _QUALITY_RANK["1080p"]
# Minimum seeders to surface. Torrents with fewer are dropped as unreliable.
MIN_SEEDERS = 10
SCRAPE_BUDGET_S = 5.0

log = logging.getLogger("app.coco_driver")


_providers: list | None = None
_providers_lock = threading.Lock()


def _provider_list() -> list:
    """The enabled providers, loaded once per process.

    cocoscrapers.sources() re-runs every provider module (load_module) on each
    call. With the v0.3.0 prefetch that means every title page visited, and a
    re-run can swap a module's globals while another scrape's threads are
    still using them. The enabled set comes from kodi_stub's fixed defaults,
    so it can't change while the app runs. An empty list (sources() failed)
    isn't kept, so the next scrape tries again.
    """
    global _providers
    if _providers is None:
        with _providers_lock:
            if _providers is None:
                found = cocoscrapers.sources(ret_all=False)
                if not found:
                    return []
                _providers = found
    return _providers


def scrape(data: dict) -> list[dict]:
    """Run all enabled Cocoscrapers sources and return a ranked source list.

    Sources are scraped concurrently (thread pool) and filtered to
    MIN_QUALITY_RANK (1080p+) and MIN_SEEDERS. Returns [{hash, magnet, quality,
    size, seeders, provider, name, tags}] sorted by (quality desc, then
    Dolby Vision > HDR > no-HDR, then seeders desc, size desc). `tags` are
    capability labels parsed from the release name (Dolby Vision, HDR10, HEVC,
    BluRay, ...).
    """
    source_list = _provider_list()

    best_by_hash: dict[str, dict] = {}
    # A list waits for its slowest provider, so the whole scrape stops after
    # SCRAPE_BUDGET_S and keeps what came in. Measured on the dev PC
    # (scripts/scrape_timing.py): every useful provider answered within
    # ~2 s; one dead one took 7 s every time. A late provider's thread
    # finishes on its own (its HTTP timeout); its results are dropped.
    pool = ThreadPoolExecutor(max_workers=max(1, len(source_list)))
    futures = {pool.submit(_scrape_source, name, cls, data): name for name, cls in source_list}
    done, late = wait(futures, timeout=SCRAPE_BUDGET_S)
    pool.shutdown(wait=False, cancel_futures=True)
    if late:
        log.info("scrape: %d provider(s) still running after %.0f s, dropped: %s",
                 len(late), SCRAPE_BUDGET_S, ", ".join(sorted(futures[f] for f in late)))
    for fut in futures:  # provider order, so ties keep the same provider
        if fut not in done:
            continue
        for name, r in fut.result():
            h = str(r.get("hash", "")).lower()  # normalize for dedupe
            seeders = _as_int(r.get("seeders", 0))
            prev = best_by_hash.get(h)
            if prev is None or seeders > prev.get("seeders", 0):
                best_by_hash[h] = {
                    "hash": h,
                    "magnet": r.get("magnet") or r.get("url", ""),
                    "quality": r.get("quality", "SD"),
                    "size": r.get("size", ""),
                    "seeders": seeders,
                    "provider": name,
                    "name": r.get("name", ""),
                    "tags": _parse_capabilities(r.get("name_info", ""), r.get("name", "")),
                }

    ranked = [
        s for s in best_by_hash.values()
        if _quality_rank(s["quality"]) >= MIN_QUALITY_RANK and s["seeders"] >= MIN_SEEDERS
    ]
    return rank_sources(ranked)


def _subs_tier(tags, want_dub: bool) -> int:
    """Anime subtitles (anime_sources.subtitle_tags), when they matter (no
    dub wanted): English named (0), unknown (1), other languages only (2)."""
    if want_dub:
        return 0
    return 0 if "EN Subs" in tags else 2 if "No EN Subs" in tags else 1


def _audio_tier(tags, want_dub: bool) -> int:
    """Anime audio (anime_sources.audio_tags): wanting a dub, Dual Audio (0)
    beats dub-only (1) beats Japanese-only (2); otherwise a dub-only release
    (no Japanese track) goes last (1) and the rest tie (0)."""
    if want_dub:
        return 0 if "Dual Audio" in tags else 1 if "Dub" in tags else 2
    return 1 if "Dub" in tags else 0


def rank_sources(sources: list[dict], want_dub: bool = False,
                 dv_only_last: bool = False) -> list[dict]:
    """Sources best first: quality (4K before 1080p), then for anime
    English subtitles (unless a dub is wanted) and the audio the user wants, then Dolby Vision before HDR before no HDR, then
    seeders, then size. Non-anime sources have no audio tags, so the audio
    tier never changes their order.

    dv_only_last (hdr_lowspec.dv_only_last): Dolby Vision-only releases go
    below everything else, 1080p included, since they can't be played
    smoothly on this PC. They stay in the list."""
    return sorted(sources, key=lambda x: (
        dv_only_last and is_dv_only(x),
        -_quality_rank(x["quality"]),
        _subs_tier(x.get("tags") or [], want_dub),
        _audio_tier(x.get("tags") or [], want_dub),
        _cap_tier(x.get("tags") or []),
        -x["seeders"],
        -_size_gb(x["size"]),
    ))
