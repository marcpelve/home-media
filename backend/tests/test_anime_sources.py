"""Anime sources from nyaa (v0.4.0, plan B): app/anime_sources.py.

The release names are real nyaa results for five test episodes, captured by
anime_source_probe.py (tests/fixtures/nyaa_names.json). Which ones hold the
episode was checked by reading each name, not derived from the code.
"""
import asyncio
import json
from pathlib import Path

import httpx

from app import anime_sources as A
from app.coco_driver import _parse_capabilities

FIX = json.loads((Path(__file__).parent / "fixtures" / "nyaa_names.json").read_text("utf-8"))

# Names in the fixture that are some OTHER episode (read by hand).
NOT_THE_EPISODE = {
    "S02E09", "S02E08", "S02E07", "S02E04", "S02E05", "S02E03", "S02E13", "S02E18",
    "Arise from the Shadow - 11", "Arise from the Shadow - 13",
    "Jujutsu Kaisen - 51", "Jujutsu Kaisen - 41", "3rd Season - 06", "Hitorigoto - 52",
    "Season 3 - 04", "Spy x Family - 34", "S03E08", "Spy x Family - 42", "S02E03",
}


def nums(case):
    return {"display": tuple(case["display"]), "absolute": case["absolute"],
            "tmdb": tuple(case["display"])}


def test_every_captured_name_is_classified_right():
    wrong = []
    for case in FIX["cases"]:
        for name in case["names"]:
            expected = not any(marker in name for marker in NOT_THE_EPISODE)
            got, _ = A.episode_matches(name, nums(case))
            if got != expected:
                wrong.append((case["case"], name, got))
    assert wrong == []


def test_packs_are_recognised():
    jjk = nums({"display": [2, 1], "absolute": 25})
    assert A.episode_matches("[SubsPlease] Jujutsu Kaisen (25-47) (1080p) [Batch]", jjk) == (True, True)
    assert A.episode_matches("[Erai-raws] Jujutsu Kaisen 2nd Season - 01 ~ 23 [1080p][BATCH]", jjk) == (True, True)
    assert A.episode_matches("Jujutsu Kaisen S02E01-E07.1080p AMZN WEB-DL", jjk) == (True, True)
    assert A.episode_matches("Jujutsu Kaisen S02E02-E07.1080p AMZN WEB-DL", jjk) == (False, False)
    assert A.episode_matches("[SubsPlease] Jujutsu Kaisen - 25 (1080p) [40737A9B].mkv", jjk) == (True, False)
    assert A.episode_matches("Jujutsu Kaisen Complete Series [1080p]", jjk) == (False, False), \
        "no numbers and no season: not guessed"
    # nyaa's "Batch"|"Complete" search for Jujutsu Kaisen (2026-12-08):
    for name, expected in (
        ("[DKB] Jujutsu Kaisen - (Season 02) [1080p][HEVC x265 10bit][Multi-Subs][Batch]", (True, True)),
        ("[EMBER] Jujutsu Kaisen (2023) (Season 2) [BDRip] [1080p] [Dual Audio HEVC 10 bits DDP] "
         "(Jujutsu Kaisen 2nd Season) (Batch)", (True, True)),
        ("[Yameii] Jujutsu Kaisen - S02 [English Dub] [CR WEB-DL 720p] - Unofficial Batch", (True, True)),
        ("[Judas] Jujutsu Kaisen (Season 03) [1080p][HEVC x265 10bit][Dual-Audio][Multi-Subs] (Batch)",
         (False, False)),
        ("[SubsPlease] Jujutsu Kaisen (48-59) (1080p) [Batch]", (False, False)),
        ("[Anime Time] Jujutsu Kaisen Season 3 (Episodes 3,4,5 (Fixed),12) [BD] [Dual Audio][1080p]",
         (False, False)),
    ):
        assert A.episode_matches(name, jjk) == expected, name


def test_audio_tags():
    assert A.audio_tags("[ToonsHub] Blue Box S02E01 1080p NF WEB-DL DUAL DDP5.1 H.264") == ["Dual Audio"]
    assert A.audio_tags("Blue Box S02E01 1080p NF WEB-DL MULTi DDP5.1 H.264-VARYG") == ["Dual Audio"]
    assert A.audio_tags("[Yameii] Solo Leveling - S02E01 [English Dub] [CR WEB-DL 1080p]") == ["Dub"]
    assert A.audio_tags("[Judas] Spy X Family - S03E02 [1080p][HEVC x265 10bit][Multi-Subs]") == []


def test_titles_and_queries():
    details = {"name": "Blue Box", "original_name": "アオのハコ"}
    alts = {"results": [{"iso_3166_1": "JP", "title": "Ao no Hako", "type": "Romaji"},
                        {"iso_3166_1": "US", "title": "Blue Box", "type": ""}]}
    titles = A.search_titles(details, alts)
    assert titles == ["Ao no Hako", "Blue Box"]
    qs = A.queries(titles, {"display": (2, 1), "absolute": 26, "tmdb": (1, 26)})
    assert qs == ['(Ao no Hako)|(Blue Box) "S02E01"|"S2 - 01"|"2nd Season - 01"|"Season 2 - 01"|"- 26"',
                  '(Ao no Hako)|(Blue Box) "Batch"|"Complete"']
    # No romaji alternative and a Japanese original name: TMDB's name only.
    assert A.search_titles(details, {"results": []}) == ["Blue Box"]


RSS = b"""<?xml version="1.0" encoding="utf-8"?>
<rss xmlns:nyaa="https://nyaa.si/xmlns/nyaa" version="2.0"><channel>
<item><title>[ToonsHub] Blue Box S02E01 1080p NF WEB-DL DUAL DDP5.1 H.264 (Ao no Hako, Dual-Audio, Multi-Subs)</title>
 <nyaa:seeders>192</nyaa:seeders><nyaa:infoHash>AAAA1111</nyaa:infoHash><nyaa:size>1.1 GiB</nyaa:size></item>
<item><title>[ToonsHub] Blue Box S02E09 1080p NF WEB-DL DUAL DDP5.1 H.264</title>
 <nyaa:seeders>573</nyaa:seeders><nyaa:infoHash>bbbb2222</nyaa:infoHash><nyaa:size>1.1 GiB</nyaa:size></item>
<item><title>[Judas] Ao no Hako (Blue Box) - S02E01 [1080p][HEVC x265 10bit][Dual-Audio][Multi-Subs] (Weekly)</title>
 <nyaa:seeders>1</nyaa:seeders><nyaa:infoHash>cccc3333</nyaa:infoHash><nyaa:size>518.2 MiB</nyaa:size></item>
</channel></rss>"""


def test_search_parses_rss_filters_and_shapes_sources():
    asked = []

    def handler(request):
        asked.append(request.url.params["q"])
        return httpx.Response(200, content=RSS)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = asyncio.run(A.search(["Ao no Hako", "Blue Box"],
                               {"display": (2, 1), "absolute": 26, "tmdb": (1, 26)},
                               _parse_capabilities, client))
    asyncio.run(client.aclose())
    assert len(asked) == 2
    assert len(out) == 1, "other episode and under-seeded releases dropped, duplicates merged"
    src = out[0]
    assert src["hash"] == "aaaa1111" and src["provider"] == "nyaa" and src["quality"] == "1080p"
    assert src["size"] == 1.1 and src["seeders"] == 192
    assert "Dual Audio" in src["tags"] and "H.264" in src["tags"]


def test_a_failing_nyaa_gives_no_sources_not_an_error():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    out = asyncio.run(A.search(["Ao no Hako"], {"display": (2, 1), "absolute": 26, "tmdb": (1, 26)},
                               _parse_capabilities, client))
    asyncio.run(client.aclose())
    assert out == []


def _anime_env(tmp_path, scrape_results, nyaa_results, settings=None):
    import copy
    import sqlite3
    from unittest.mock import patch

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.db import init_db
    from app.routers.sources import router

    fx = json.loads((Path(__file__).parent / "fixtures" / "anime_layouts.json").read_text("utf-8"))
    bb = fx["shows"]["blue_box"]
    details = dict(copy.deepcopy(bb["details"]), external_ids={"imdb_id": "tt1"},
                   first_air_date="2024-10-03", aliases=[], _type="tv")
    db = tmp_path / "a.db"
    init_db(db)
    conn = sqlite3.connect(db)
    for k, v in (settings or {}).items():
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (k, v))
    conn.commit()
    conn.close()

    class Tmdb:
        async def title_typed(self, tmdb_id, media_type, need_imdb=True):
            return dict(details)

        async def episode_groups_full(self, tmdb_id, d):
            return copy.deepcopy(bb["groups"])

        async def season_episodes(self, tmdb_id, s):
            return {"episodes": []}

        async def alternative_titles(self, tmdb_id):
            return {"results": [{"iso_3166_1": "JP", "title": "Ao no Hako", "type": "Romaji"}]}

    class Torbox:
        async def check_cached(self, h):
            return h == "nyaa-dual"

        async def check_cached_many(self, hashes):
            return {h: await self.check_cached(h) for h in hashes}

    app = FastAPI()
    app.include_router(router)
    app.state.tmdb_client = Tmdb()
    app.state.torbox_client = Torbox()
    app.state.db_path = str(db)
    calls = {"scrape": [], "nyaa": []}

    def fake_scrape(data):
        calls["scrape"].append(data)
        return scrape_results

    async def fake_search(titles, numbers, capabilities, client=None):
        calls["nyaa"].append((titles, numbers))
        return nyaa_results

    p1 = patch("app.routers.sources.scrape", side_effect=fake_scrape)
    p2 = patch("app.anime_sources.search", side_effect=fake_search)
    return TestClient(app), calls, (p1, p2)


def _src(h, quality="1080p", seeders=50, tags=(), provider="nyaa"):
    return {"hash": h, "quality": quality, "size": 1.1, "seeders": seeders,
            "provider": provider, "name": h, "tags": list(tags)}


def test_anime_episode_searches_nyaa_and_cocoscrapers_by_the_real_numbers(tmp_path):
    coco = [_src("coco-1", provider="1337x", seeders=80)]
    nyaa = [_src("nyaa-dual", seeders=40, tags=["Dual Audio"]), _src("nyaa-dub", seeders=90, tags=["Dub"]),
            _src("coco-1", seeders=10), _src("nyaa-720", quality="720p", seeders=500)]
    client, calls, patches = _anime_env(tmp_path, coco, nyaa)
    with patches[0], patches[1]:
        body = client.post("/sources/207347", json={"media_type": "tv", "season": 1, "episode": 26}).json()
    assert calls["scrape"][0]["season"] == "2" and calls["scrape"][0]["episode"] == "1"
    titles, numbers = calls["nyaa"][0]
    assert titles == ["Ao no Hako", "Blue Box"]
    assert numbers == {"tmdb": (1, 26), "display": (2, 1), "absolute": 26}
    assert body["key"] == {"tmdb_id": 207347, "type": "tv", "season": 1, "episode": 26}
    hashes = [s["hash"] for s in body["sources"]]
    # Original audio wanted (the default): the dub-only release goes last;
    # 720p is dropped; the duplicate keeps the better-seeded copy.
    assert hashes == ["coco-1", "nyaa-dual", "nyaa-dub"]
    assert body["sources"][0]["seeders"] == 80
    assert [s["cached"] for s in body["sources"]] == [False, True, False]


def test_wanting_a_dub_puts_dual_audio_first(tmp_path):
    nyaa = [_src("plain", seeders=300), _src("nyaa-dual", seeders=40, tags=["Dual Audio"]),
            _src("nyaa-dub", seeders=90, tags=["Dub"])]
    client, calls, patches = _anime_env(tmp_path, [], nyaa,
                                        settings={"audio_lang": "en", "prefer_original_audio": ""})
    with patches[0], patches[1]:
        body = client.post("/sources/207347", json={"media_type": "tv", "season": 1, "episode": 26}).json()
    assert [s["hash"] for s in body["sources"]] == ["nyaa-dual", "nyaa-dub", "plain"]


def test_a_slow_nyaa_is_cut_off_at_the_budget(monkeypatch):
    import time as _time

    monkeypatch.setattr(A, "NYAA_BUDGET_S", 0.3)

    async def slow(request):
        await asyncio.sleep(5)
        return httpx.Response(200, content=RSS)

    client = httpx.AsyncClient(transport=httpx.MockTransport(slow))
    t = _time.monotonic()
    out = asyncio.run(A.search(["Ao no Hako"], {"display": (2, 1), "absolute": 26, "tmdb": (1, 26)},
                               _parse_capabilities, client))
    assert out == [] and _time.monotonic() - t < 3


def test_a_pack_listing_its_episodes_only_matches_those():
    # nyaa, 2026-12-08: this pack played S03E05 for S3E2 before.
    s3e2 = {"display": (3, 2), "absolute": 49, "tmdb": (1, 49)}
    name = ("[Anime Time] Jujutsu Kaisen Season 3 (Episodes 3,4,5 (Fixed),12) [BD] [Dual Audio]"
            "[1080p][HEVC 10bit x265][OPUS] [Batch]")
    assert A.episode_matches(name, s3e2)[0] is False
    assert A.episode_matches(name, {"display": (3, 4), "absolute": 51, "tmdb": (1, 51)})[0] is True


def test_an_anime_pack_without_the_episode_plays_nothing_rather_than_another():
    from app.torbox import pick_file

    files = [{"file_id": i, "name": f"Jujutsu Kaisen - S03E{e:02d} - Title.mkv", "size": 700 + e}
             for i, e in enumerate((3, 4, 5, 12))]
    assert pick_file(files, 1, 49, {"display": (3, 2), "absolute": 49, "tmdb": (1, 49)}) is None
    # A single-file torrent is still played (its name may not say the episode).
    assert pick_file(files[:1], 1, 49, {"display": (3, 2), "absolute": 49, "tmdb": (1, 49)}) is not None
    # Non-anime keeps the old fallback (largest file).
    assert pick_file(files, 3, 2)["name"].endswith("S03E12 - Title.mkv")


def test_subtitle_tags_from_names():
    tag = A.subtitle_tags
    assert tag("[SubsPlease] Jujutsu Kaisen - 26 (1080p) [B73D2DD3].mkv") == ["EN Subs"]
    assert tag("Jujutsu Kaisen S02E01-E07.1080p AMZN WEB-DL DDP2.0 H 264-VARYG (Multi-Subs)") == ["EN Subs"]
    assert tag("[Erai-raws] Jujutsu Kaisen 2nd Season - 02 [1080p][Multiple Subtitle] [ENG][POR-BR]") == ["EN Subs"]
    assert tag("JUJUTSU KAISEN S03E12 VOSTFR 1080p WEB x264") == ["No EN Subs"]
    assert tag("Jujutsu Kaisen S01E01 MULTi SUBFRENCH 1080p") == ["No EN Subs"]
    assert tag("[Yameii] Jujutsu Kaisen - S02E02 [English Dub] [CR WEB-DL 1080p]") == []
    # The user's French-only release (2026-12-09): the name doesn't say, so
    # no tag (it came from Cocoscrapers' all-category nyaa, now off).
    assert tag("Jujutsu.Kaisen.S03E05.MULTi.1080p.BluRay.x265-KAF") == []
    # nyaa's English-translated category vouches for an untagged name.
    assert tag("Some Show - 05 [1080p].mkv", english_category=True) == ["EN Subs"]


def test_english_subtitles_rank_first_unless_a_dub_is_wanted():
    from app.coco_driver import rank_sources

    def src(h, tags, seeders):
        return {"hash": h, "quality": "1080p", "size": 1.0, "seeders": seeders, "tags": tags}

    srcs = [src("fr", ["No EN Subs"], 500), src("unknown", [], 300), src("en", ["EN Subs"], 20)]
    assert [s["hash"] for s in rank_sources(srcs)] == ["en", "unknown", "fr"]
    assert [s["hash"] for s in rank_sources(srcs, want_dub=True)] == ["fr", "unknown", "en"]
