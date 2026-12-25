"""Anime sources from nyaa.si (v0.4.0, plan B).

Cocoscrapers searches general torrent sites by "Show S01E26", which finds
little for anime: TMDB lumps many shows into one season, and anime releases
are named by the real season ("Blue Box S02E01", "2nd Season - 01") or by
the absolute number ("Jujutsu Kaisen - 25", "(25-47) [Batch]"). nyaa.si is
the anime torrent index; its RSS search is a keyless query API.

The 2026-12-08 probe (docs/plan-v0.4.0.md, round 2): nyaa found every test
episode (Blue Box, Solo Leveling, Jujutsu Kaisen and Apothecary Diaries
season 2, Spy x Family S3) with 10-75 results per query, while TorBox's
Search API and AnimeTosho's feed didn't resolve on the dev PC's network.

Used by routers/sources.py for anime episodes (seasons.is_anime), next to
Cocoscrapers. Results have Cocoscrapers' shape (hash, quality, size,
seeders, provider, name, tags), so ranking, the Torbox cached check, the
source cache and the frontend need nothing new.

nyaa's search matches words, not numbers, so a query returns other
episodes too: every result's name is parsed (episode_matches) and only the
ones that hold the wanted episode are kept, season packs included.
"""

from __future__ import annotations

import asyncio
import logging
import re
import xml.etree.ElementTree as ET

import httpx

from app import tls

log = logging.getLogger("app.anime_sources")

NYAA_URL = "https://nyaa.si/"
NYAA_NS = {"nyaa": "https://nyaa.si/xmlns/nyaa"}
# Anime - English-translated: where subbed and dual-audio releases live.
NYAA_CATEGORY = "1_2"
# Short connect timeout and a cap on the whole search: on 2026-12-08 nyaa
# connections timed out now and then (15 s each, ~30 s for one list). A
# slow nyaa now costs at most NYAA_BUDGET_S; Cocoscrapers' torrentio still
# finds most anime.
TIMEOUT = httpx.Timeout(8.0, connect=4.0)
NYAA_BUDGET_S = 9.0
# nyaa releases are thinner seeded than general sites, and TorBox's cache
# matters more than seeds; Cocoscrapers keeps its own minimum of 10.
MIN_SEEDERS = 2

_ORDINALS = {1: "1st", 2: "2nd", 3: "3rd"}


def ordinal(n: int) -> str:
    return _ORDINALS.get(n, f"{n}th")


def romaji_title(details: dict, alternative_titles: dict | None) -> str | None:
    """The show's romanized Japanese title ("Ao no Hako"), which most anime
    releases are named by: TMDB's alternative title of type "Romaji", else
    a Latin-script Japanese one, else the original name when it's Latin."""
    alts = (alternative_titles or {}).get("results") or []
    for a in alts:
        if "romaji" in (a.get("type") or "").lower() and a.get("title"):
            return a["title"].strip()
    for a in alts:
        t = (a.get("title") or "").strip()
        if a.get("iso_3166_1") == "JP" and t and t.isascii():
            return t
    original = (details.get("original_name") or "").strip()
    return original if original and original.isascii() else None


def search_titles(details: dict, alternative_titles: dict | None) -> list[str]:
    """The names to search under: romaji first, then TMDB's (usually
    English) name when it differs."""
    out = []
    for t in (romaji_title(details, alternative_titles), (details.get("name") or "").strip()):
        t = re.sub(r"[\[\]():!?]", " ", t or "").strip()
        t = re.sub(r"\s+", " ", t)
        if t and t.lower() not in {x.lower() for x in out}:
            out.append(t)
    return out


def queries(titles: list[str], numbers: dict) -> list[str]:
    """Two nyaa searches, in its OR syntax ("(A)|(B)" for the titles,
    "x"|"y" for the episode's names); checked by hand on 2026-12-08, one
    returned only Jujutsu Kaisen S2E2, in every naming style:
      1. the episode: "S02E02", "S2 - 02", "2nd Season - 02",
         "Season 2 - 02" and the absolute "- 26";
      2. packs: "Batch" | "Complete" (whole-season and range packs).
    nyaa ignores bare numbers ("Jujutsu Kaisen 26" just lists the newest
    uploads), so every number is in a quoted phrase."""
    if not titles:
        return []
    s, e = numbers["display"]
    absolute = numbers.get("absolute") or e
    show = "|".join(f"({t})" for t in titles)
    names = [f'"S{s:02d}E{e:02d}"', f'"S{s} - {e:02d}"', f'"{ordinal(s)} Season - {e:02d}"',
             f'"Season {s} - {e:02d}"', f'"- {absolute:02d}"']
    if s == 1 and absolute != e:
        names.append(f'"- {e:02d}"')
    return [f"{show} {'|'.join(names)}", f'{show} "Batch"|"Complete"']


# -- matching a release name to the wanted episode ---------------------------

_SXE = re.compile(r"(?<![a-z0-9])s(\d{1,2})[ ._]?e(\d{1,4})(?:[ ._]?(?:-|~)[ ._]?e?(\d{1,4}))?(?!\d)", re.I)
_SEASON = re.compile(r"(?<![a-z0-9])(?:s(\d{1,2})(?![0-9e])|(\d{1,2})(?:st|nd|rd|th)[ ._]season|season[ ._]?(\d{1,2}))", re.I)
# " - 05", " - 05v2", " - 01 ~ 23", " - 01-12"
_DASH = re.compile(r"(?:^|[\s_\]\)])-\s*(\d{1,4})(?:v\d+)?(?:\s*(?:~|-)\s*(\d{1,4}))?(?=$|[\s_.\[\(]|v\d)", re.I)
# "(25-47)", "[01-12]", "(01 ~ 23)"
_PAREN_RANGE = re.compile(r"[\(\[]\s*(\d{1,4})\s*(?:-|~)\s*(\d{1,4})\s*[\)\]]")
# Numbers that are never episodes.
_PACK_WORDS = re.compile(r"(?<![a-z])(?:batch|complete)(?![a-z])", re.I)
_NOT_EP = re.compile(r"\b(?:\d{3,4}p|x26[45]|h\.?26[45]|\d+bit|\d+(?:\.\d)?\s*(?:gib|mib|gb|mb)|19\d\d|20\d\d)\b", re.I)


_EP_LIST = re.compile(r"(?<![a-z])(?:episodes?|eps?)\.?\s*((?:\d{1,4}(?:\s*\([^)]*\))?\s*(?:[,&+~-]|and)\s*)+\d{1,4})", re.I)


def _listed_episodes(name: str) -> set[int] | None:
    """The episodes a pack names: "Episodes 3,4,5 (Fixed),12" -> {3, 4, 5,
    12}; "Eps 1-6" -> 1..6. None when the name lists none."""
    m = _EP_LIST.search(name)
    if not m:
        return None
    text = re.sub(r"\([^)]*\)", " ", m.group(1))
    out: set[int] = set()
    for part in re.split(r"\s*(?:,|&|\+|and)\s*", text):
        r = re.match(r"(\d+)\s*(?:-|~)\s*(\d+)$", part.strip())
        if r:
            out |= set(range(int(r.group(1)), int(r.group(2)) + 1))
        elif part.strip().isdigit():
            out.add(int(part.strip()))
    return out or None


def _season_marks(name: str) -> set[int]:
    marks = set()
    for m in _SEASON.finditer(name):
        n = next(g for g in m.groups() if g)
        marks.add(int(n))
    return marks


def episode_matches(name: str, numbers: dict) -> tuple[bool, bool]:
    """(holds the episode, is a pack) for a release name.

    - S02E01 / S02E01-E07: the real season and episode decide.
    - Otherwise a season marker ("S2", "2nd Season", "Season 2") makes a
      dash number ("- 01", "- 01 ~ 23") an episode of that season;
    - with no marker, a dash or bracketed number is absolute ("- 25",
      "(25-47) [Batch]"); for a first season both readings agree.
    A name with none of these (a "Complete" pack, an unrelated release) is
    not kept: guessing would put the wrong episode on screen."""
    s, e = numbers["display"]
    absolute = numbers.get("absolute") or e
    clean = _NOT_EP.sub(" ", name)

    sxe = list(_SXE.finditer(clean))
    if sxe:
        for m in sxe:
            season, first = int(m.group(1)), int(m.group(2))
            last = int(m.group(3)) if m.group(3) else first
            if season == s and first <= e <= last:
                return True, last > first
        return False, False

    marks = _season_marks(clean)
    listed = _listed_episodes(clean)
    if listed is not None:
        # "(Episodes 3,4,5 (Fixed),12)": a pack of just those episodes.
        if marks and s not in marks:
            return False, False
        return (e in listed or (not marks and absolute in listed)), len(listed) > 1
    ranges = [(int(a), int(b) if b else int(a)) for a, b in _DASH.findall(clean)]
    ranges += [(int(a), int(b)) for a, b in _PAREN_RANGE.findall(clean)]
    if not ranges:
        # A whole-season pack names the season but no episodes:
        # "(Season 02) [Batch]", "S02 [English Dub] - Unofficial Batch".
        if s in marks and _PACK_WORDS.search(clean):
            return True, True
        return False, False
    if marks:
        if s not in marks:
            return False, False
        for first, last in ranges:
            if first <= e <= last:
                return True, last > first
        return False, False
    for first, last in ranges:
        if first <= absolute <= last or (s == 1 and first <= e <= last):
            return True, last > first
    return False, False


# -- turning nyaa items into sources ------------------------------------------

def _quality(name: str) -> str:
    n = name.lower()
    if "2160p" in n or re.search(r"(?<![a-z0-9])4k(?![a-z0-9])", n):
        return "4K"
    if "1080p" in n:
        return "1080p"
    if "720p" in n:
        return "720p"
    return "SD"


def _size_gb(size: str) -> float | None:
    """nyaa's "1.1 GiB" / "518.2 MiB" -> GB as a number (Cocoscrapers' form,
    shown as "1.1 GB")."""
    m = re.match(r"\s*([\d.]+)\s*(GiB|MiB|KiB|TiB)", size or "", re.I)
    if not m:
        return None
    n = float(m.group(1))
    gb = {"tib": n * 1024, "gib": n, "mib": n / 1024, "kib": n / 1024 / 1024}[m.group(2).lower()]
    return round(gb, 2)


def audio_tags(name: str) -> list[str]:
    """"Dual Audio" for releases with Japanese and dubbed tracks; "Dub" for
    a dub-only release (no Japanese track)."""
    # Bare "DUAL" / "MULTi" (scene style: "DUAL-VARYG") count; "Multi-Subs"
    # is subtitles, not audio.
    if re.search(r"dual[ ._-]?audio|multi[ ._-]?audio"
                 r"|(?<![a-z])(?:dual|multi)(?![a-z]|[ ._-]?sub)", name, re.I):
        return ["Dual Audio"]
    if re.search(r"english[ ._-]?dub|(?<![a-z])dub(?:bed)?(?![a-z])", name, re.I):
        return ["Dub"]
    return []


# English subtitles, from the release name alone (no extra requests; the
# tracks themselves are only known once a file is opened). The user found a
# French-only release in an anime list (2026-12-09): it came from
# Cocoscrapers' own nyaa provider, which searches every category.
_EN_SUBS = re.compile(
    r"multi[ ._-]?subs?(?![a-z])|multiple[ ._-]subtitle|(?<![a-z])eng(?:lish)?(?![a-z])"
    r"|(?<![a-z])en[ ._-]?subs?(?![a-z])", re.I)
# Groups whose releases carry English subtitles (seen in the probe's names).
_EN_GROUPS = re.compile(
    r"^\s*\[(?:subsplease|erai-raws|horriblesubs|toonshub|judas|ember|asw|dkb|anime time"
    r"|kaizoku|lostyears|kawasubs|tenrai-sensei|minidual|breeze|trix|whomst|commie|gjm)\]", re.I)
# Other languages' subtitles with no sign of English ones.
_OTHER_SUBS = re.compile(
    r"(?<![a-z])(?:vostfr|vost|subfrench|truefrench|french|vff?|gersub|german|castellano"
    r"|latino|legendado|subita|vostes)(?![a-z])", re.I)


def subtitle_tags(name: str, english_category: bool = False) -> list[str]:
    """["EN Subs"] when the name (or its group) says English subtitles, or
    it came from nyaa's English-translated category; ["No EN Subs"] when it
    names only other languages' subtitles (VOSTFR, German, ...); [] when
    the name doesn't say. A dub-only release ("English Dub") is left
    untagged: its English is the audio."""
    if _OTHER_SUBS.search(name) and not _EN_SUBS.search(name):
        return ["No EN Subs"]
    if "Dub" in audio_tags(name):
        return []
    if english_category or _EN_SUBS.search(name) or _EN_GROUPS.search(name):
        return ["EN Subs"]
    return []


def parse_rss(content: bytes) -> list[dict]:
    root = ET.fromstring(content)
    out = []
    for item in root.findall("./channel/item"):
        h = (item.findtext("nyaa:infoHash", "", NYAA_NS) or "").strip().lower()
        if not h:
            continue
        try:
            seeders = int(item.findtext("nyaa:seeders", "0", NYAA_NS) or 0)
        except ValueError:
            seeders = 0
        out.append({"hash": h, "name": (item.findtext("title") or "").strip(),
                    "seeders": seeders, "size": item.findtext("nyaa:size", "", NYAA_NS) or ""})
    return out


def _cap_name(name: str) -> str:
    """The name in the form the capability tagger reads: anime releases
    write "H.264" / "H 264" / "WEB-DL", which its tokens would split."""
    n = name.lower()
    n = re.sub(r"h[ .]?264", "h264", n)
    n = re.sub(r"h[ .]?265", "hevc", n)
    return n.replace("web-dl", "webdl")


def to_sources(items: list[dict], numbers: dict, capabilities) -> list[dict]:
    """nyaa items that hold the episode, as sources (best copy per hash)."""
    best: dict[str, dict] = {}
    for it in items:
        ok, pack = episode_matches(it["name"], numbers)
        if not ok or it["seeders"] < MIN_SEEDERS:
            continue
        # Searched in nyaa's "English-translated" category (NYAA_CATEGORY).
        tags = (capabilities(_cap_name(it["name"]), it["name"]) + audio_tags(it["name"])
                + subtitle_tags(it["name"], english_category=True))
        if pack:
            tags.append("Season Pack")
        src = {"hash": it["hash"], "magnet": f"magnet:?xt=urn:btih:{it['hash']}",
               "quality": _quality(it["name"]), "size": _size_gb(it["size"]),
               "seeders": it["seeders"], "provider": "nyaa", "name": it["name"], "tags": tags}
        prev = best.get(it["hash"])
        if prev is None or src["seeders"] > prev["seeders"]:
            best[it["hash"]] = src
    return list(best.values())


_client: httpx.AsyncClient | None = None


def _shared_client() -> httpx.AsyncClient:
    """One client for the app's life: kept-alive connections mean fewer
    fresh TLS handshakes with nyaa, which is where its timeouts happened."""
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(verify=tls.context(), timeout=TIMEOUT, follow_redirects=True,
                                    headers={"User-Agent": "home-media (personal media app)"})
    return _client


async def search(titles: list[str], numbers: dict, capabilities,
                 client: httpx.AsyncClient | None = None) -> list[dict]:
    """Every matching nyaa release for one episode. A failed or slow query
    is logged and skipped (the whole search stops after NYAA_BUDGET_S):
    nyaa being down must not cost the Cocoscrapers results."""
    client = client or _shared_client()
    started = asyncio.get_running_loop().time()

    async def one(q):
        try:
            r = await client.get(NYAA_URL, params={"page": "rss", "q": q, "c": NYAA_CATEGORY,
                                                   "f": "0", "s": "seeders", "o": "desc"})
            r.raise_for_status()
            return parse_rss(r.content)
        except Exception as e:
            log.warning("nyaa: %r failed: %s", q, type(e).__name__)
            return []

    qs = queries(titles, numbers)
    tasks = [asyncio.ensure_future(one(q)) for q in qs]
    done, pending = await asyncio.wait(tasks, timeout=NYAA_BUDGET_S)
    for t in pending:
        t.cancel()
    if pending:
        log.warning("nyaa: %d of %d queries still running after %.0f s, dropped",
                    len(pending), len(qs), NYAA_BUDGET_S)
    items = [it for t in tasks if t in done for it in t.result()]
    sources = to_sources(items, numbers, capabilities)
    log.info("nyaa: S%sE%s, %d queries, %d results, %d match, %.1f s",
             numbers["display"][0], numbers["display"][1], len(qs), len(items), len(sources),
             asyncio.get_running_loop().time() - started)
    return sources
