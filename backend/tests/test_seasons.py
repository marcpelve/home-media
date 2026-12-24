"""Real seasons for anime (v0.4.0, plan A1/A2): app/seasons.py.

Fixtures were captured from TMDB by scripts/anime_survey.py
(tests/fixtures/anime_layouts.json), not written from the code.
"""
import asyncio
import copy
import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app import seasons as S
from app.db import init_db
from app.main import app
from app.sync import _merge_doc as merge_doc, build_title_doc, doc_data_ts

FIX = json.loads((Path(__file__).parent / "fixtures" / "anime_layouts.json").read_text("utf-8"))["shows"]


def show(name):
    f = FIX[name]
    return copy.deepcopy(f["details"]), copy.deepcopy(f["groups"])


def layout_counts(layout):
    return [len(s["episodes"]) for s in layout["seasons"]]


def test_blue_box_gets_its_two_seasons():
    d, groups = show("blue_box")
    assert len(S.aired_episodes(d)) == 34 and {s for s, _ in S.aired_episodes(d)} == {1}
    g = S.auto_group(d, groups)
    assert g["name"] == "Seasons" and g["type"] == 6
    layout, missing = S.build_group_layout(d, g)
    assert missing == []
    assert layout_counts(layout)[0] == 25 and len(layout["seasons"]) == 2
    # TMDB S1E26 is season 2 episode 1, both ways.
    assert S.to_display(layout, 1, 26) == (2, 1)
    assert S.to_display(layout, 1, 25) == (1, 25)
    assert S.to_tmdb(layout, 2, 9) == (1, 34)


def test_other_lumped_shows():
    for name, counts in (("jujutsu_kaisen", [24, 23, 12]), ("solo_leveling", [12, 13])):
        d, groups = show(name)
        layout, _ = S.build_group_layout(d, S.auto_group(d, groups))
        assert layout_counts(layout)[:len(counts)] == counts, name


def test_tmdb_seasons_kept_when_already_right_or_no_group():
    d, groups = show("spy_x_family")   # TMDB has its 3 seasons; no "Seasons" group
    assert S.auto_group(d, groups) is None
    d, groups = show("sentenced_hero")  # no groups at all
    assert S.auto_group(d, groups) is None


def test_a_group_far_behind_is_not_used():
    # Boruto's "Seasons" group stops ~88 episodes before TMDB's latest.
    d, groups = show("boruto")
    seasons_group = next(g for g in groups if g["name"] == "Seasons")
    assert S.build_group_layout(d, seasons_group) == (None, [])
    assert S.auto_group(d, groups) is None


def test_a_group_slightly_behind_gets_the_new_episodes_on_its_last_season():
    d, groups = show("blue_box")
    g = next(x for x in groups if x["name"] == "Seasons" and x["type"] == 6)
    last = g["groups"][-1]
    last["episodes"] = [e for e in last["episodes"]
                        if (e["season_number"], e["episode_number"]) not in {(1, 33), (1, 34)}]
    layout, missing = S.build_group_layout(d, g)
    assert missing == [(1, 33), (1, 34)]
    S.append_missing(layout, missing, {1: {"episodes": [
        {"episode_number": 33, "name": "Thirty-three"}, {"episode_number": 34, "name": "Let's Keep It a Secret"}]}})
    s2 = layout["seasons"][-1]["episodes"]
    assert [(e["s_tmdb"], e["e_tmdb"]) for e in s2[-2:]] == [(1, 33), (1, 34)]
    assert s2[-1]["name"] == "Let's Keep It a Secret" and S.to_display(layout, 1, 34)[0] == 2


def test_a_gap_in_the_middle_rejects_the_group():
    d, groups = show("solo_leveling")
    g = next(x for x in groups if x["name"] == "Seasons")
    g["groups"][0]["episodes"] = g["groups"][0]["episodes"][1:]  # drop S1E1
    assert S.build_group_layout(d, g) == (None, [])


def test_choices_and_stored_choice():
    d, groups = show("black_clover")
    ch = S.choices(d, groups)
    assert ch[0] == {"id": "tmdb", "name": "TMDB order"}
    assert all(c["seasons"] >= 2 for c in ch[1:])
    seasons_group = S.auto_group(d, groups)
    assert S.resolve_group(d, groups, "tmdb") is None
    assert S.resolve_group(d, groups, "auto") is seasons_group
    assert S.resolve_group(d, groups, "group:gone") is seasons_group, "a vanished group falls back"


def test_non_anime_makes_no_requests():
    class Client:
        async def episode_groups_full(self, *a):
            raise AssertionError("no requests for non-anime")
    d, _ = show("blue_box")
    d["genres"] = [{"id": 18}]
    out = asyncio.run(S.season_layout(Client(), None, d))
    assert out == {"layout": None, "layout_choices": [], "layout_choice": "auto"}


def _api(tmp_path, monkeypatch):
    db = tmp_path / "s.db"
    init_db(db)
    d, groups = show("blue_box")

    class FakeTmdb:
        def is_configured(self):
            return True

        async def title_typed(self, tmdb_id, media_type, need_imdb=True):
            return dict(d, _type=media_type)

        async def episode_groups_full(self, tmdb_id, details):
            return groups

        async def season_episodes(self, tmdb_id, season):
            return {"episodes": []}

    return db, FakeTmdb()


def test_title_response_and_choice_endpoint(tmp_path, monkeypatch):
    db, fake = _api(tmp_path, monkeypatch)
    with TestClient(app) as client:
        app.state.db_path = str(db)
        app.state.tmdb_client = fake
        t = client.get("/tmdb/title/207347?type=tv").json()
        assert t["layout"]["group_name"] == "Seasons" and t["layout_choice"] == "auto"
        assert t["layout_choices"][0]["id"] == "tmdb"
        r = client.put("/tmdb/layout/207347", json={"choice": "tmdb"})
        assert r.status_code == 200 and r.json()["layout"] is None
        assert client.get("/tmdb/title/207347?type=tv").json()["layout_choice"] == "tmdb"
        assert client.put("/tmdb/layout/207347", json={"choice": "bogus"}).status_code == 400
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    doc = build_title_doc(conn, 207347, "tv")
    assert doc["season_layout"]["choice"] == "tmdb"
    assert doc_data_ts(doc) >= doc["season_layout"]["chosen_at"]
    conn.close()


def test_layout_choice_syncs_newest_wins(tmp_path):
    db = tmp_path / "m.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO titles (tmdb_id, type, title, updated_at) VALUES (7, 'tv', 'T', '2026-12-01 00:00:00')")
    conn.execute("INSERT INTO season_layout VALUES (7, 'tv', 'auto', '2026-12-05 10:00:00')")
    conn.commit()
    base = build_title_doc(conn, 7, "tv")
    older = dict(base, season_layout={"choice": "tmdb", "chosen_at": "2026-12-04 10:00:00"})
    newer = dict(base, season_layout={"choice": "group:abc", "chosen_at": "2026-12-06 10:00:00"})
    merge_doc(conn, older)
    assert conn.execute("SELECT choice FROM season_layout").fetchone()[0] == "auto"
    merge_doc(conn, newer)
    assert conn.execute("SELECT choice FROM season_layout").fetchone()[0] == "group:abc"
    conn.close()


def test_continue_watching_and_downloads_use_the_real_numbers(tmp_path):
    """Blue Box TMDB S1E26 shows as S2 E1 on its Continue Watching card, and
    a download of it is named and labelled S02E01 while its row keeps TMDB's
    numbers (dedupe, playback and delete use those)."""
    from app.downloads import DownloadManager
    from app.library import build_library

    db, fake = _api(tmp_path, None)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO titles (tmdb_id, type, title) VALUES (207347, 'tv', 'Blue Box')")
    conn.execute("INSERT INTO watch_progress (title_id, type, season, episode, position_ms, "
                 "duration_ms, completed, completed_at) VALUES (207347, 'tv', 1, 25, 1, 1, 1, "
                 "'2026-12-01 10:00:00')")
    conn.commit()
    conn.close()
    with TestClient(app) as client:
        app.state.db_path = str(db)
        app.state.tmdb_client = fake
        items = client.get("/watch").json()["items"]
    card = next(it for it in items if it["title_id"] == 207347)
    assert card["anime"] is True, "the Anime tab's flag (v0.4.2)"
    assert (card["season"], card["episode"]) == (1, 26)
    assert (card["display_season"], card["display_episode"]) == (2, 1)

    mgr = DownloadManager(db_path=db, dest_dir=tmp_path / "dl")
    mgr._run = lambda *a, **k: None  # no worker: only the row and its name

    async def start():
        return mgr.start("h", "https://cdn/x", title_id=207347, media_type="tv", season=1,
                         episode=26, filename="[Group] Ao no Hako S2 - 01.mkv",
                         display_season=2, display_episode=1)
    import asyncio as aio

    async def run():
        async with mgr:
            dl_id = await start()
            for t in list(mgr._tasks.values()):
                t.cancel()
            return dl_id
    dl_id = aio.run(run())
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    row = dict(conn.execute("SELECT * FROM downloads WHERE id = ?", (dl_id,)).fetchone())
    conn.close()
    assert (row["season"], row["episode"]) == (1, 26)
    assert (row["display_season"], row["display_episode"]) == (2, 1)
    assert row["file_path"].replace("\\", "/").endswith("Blue Box/Season 02/Blue Box S02E01.mkv")


def test_bare_group_episodes_get_their_details_from_tmdb_seasons():
    # The survey kept only numbers and dates; if TMDB's group episodes ever
    # come without names/stills, they're filled from the season payloads.
    d, groups = show("solo_leveling")
    asked = []

    class Client:
        async def episode_groups_full(self, tmdb_id, details):
            return groups

        async def season_episodes(self, tmdb_id, season):
            asked.append(season)
            return {"episodes": [{"episode_number": e, "name": f"Ep {e}", "still_path": f"/s{e}.jpg"}
                                 for e in range(1, 26)]}
    out = asyncio.run(S.season_layout(Client(), None, d))
    first = out["layout"]["seasons"][1]["episodes"][0]
    assert (first["s_tmdb"], first["e_tmdb"], first["name"], first["still_path"]) == (1, 13, "Ep 13", "/s13.jpg")
    assert asked == [1]


def test_pack_file_picking_for_anime_episodes():
    """Blue Box S2 E1 (TMDB S1E26) in the pack styles anime releases use."""
    from app.torbox import pick_file

    def files(*names):
        return [{"file_id": i, "name": n, "size": 1000} for i, n in enumerate(names)]

    d, groups = show("blue_box")
    layout, _ = S.build_group_layout(d, S.auto_group(d, groups))
    nums = S.episode_numbers(d, layout, 1, 26)
    assert nums == {"tmdb": (1, 26), "display": (2, 1), "absolute": 26}
    whole = files(*[f"[Group] Ao no Hako - {i:02d} (1080p).mkv" for i in range(1, 38)])
    assert pick_file(whole, 1, 26, nums)["name"].endswith("- 26 (1080p).mkv"), "absolute before plain"
    s2 = files(*[f"[Group] Ao no Hako 2nd Season - {i:02d} [1080p].mkv" for i in range(1, 13)])
    assert "- 01 [" in pick_file(s2, 1, 26, nums)["name"]
    dash = files("Ao no Hako S1 - 01.mkv", "Ao no Hako S2 - 01.mkv", "Ao no Hako S2 - 02.mkv")
    assert pick_file(dash, 1, 26, nums)["name"] == "Ao no Hako S2 - 01.mkv"
    sxe = files("Blue.Box.S02E02.mkv", "Blue.Box.S02E01.mkv")
    assert pick_file(sxe, 1, 26, nums)["name"] == "Blue.Box.S02E01.mkv"
    # Not fooled by 1080p, and v2 releases count.
    plain = {"tmdb": (1, 10), "display": (1, 10), "absolute": 10}
    assert pick_file(files("Show - 08 [1080p].mkv", "Show - 10v2 [1080p].mkv"), 1, 10, plain)["name"] \
        == "Show - 10v2 [1080p].mkv"
    # Non-anime keeps the old behaviour.
    assert pick_file(files("Show.S01E02.mkv", "Show.S01E01.mkv"), 1, 1)["name"] == "Show.S01E01.mkv"


def test_full_subtitles_over_signs_and_songs():
    """mpv picks the default+forced "Signs & Songs" track; with Japanese audio
    the full English track is wanted (the user's Kaizoku pack, 2026-12-09)."""
    from app.mpv import MpvClient

    def client(tracks):
        c = MpvClient.__new__(MpvClient)
        sent = []
        c.get_property = lambda name: tracks
        c.command = lambda cmd: sent.append(cmd) or {"error": "success"}
        return c, sent

    tracks = [
        {"id": 1, "type": "audio", "lang": "jpn", "selected": True},
        {"id": 1, "type": "sub", "lang": "eng", "title": "Signs & Songs [Kaizoku]",
         "default": True, "forced": True, "selected": True},
        {"id": 2, "type": "sub", "lang": "eng", "title": "Full Subtitles [Kaizoku]"},
    ]
    c, sent = client(tracks)
    assert c.choose_full_subtitles(["en"]) == "Signs & Songs [Kaizoku] -> Full Subtitles [Kaizoku]"
    assert sent == [["set_property", "sid", 2]]
    # English audio (a dub): signs only is right; nothing changes.
    dub = [dict(tracks[0], lang="eng"), *tracks[1:]]
    c, sent = client(dub)
    assert c.choose_full_subtitles(["en"]) is None and sent == []
    # One English track: nothing to choose.
    c, sent = client(tracks[:2])
    assert c.choose_full_subtitles(["en"]) is None and sent == []


def test_library_titles_say_whether_they_are_anime(tmp_path):
    """v0.4.2: from the TMDB details cached when the page was opened (Blue
    Box's real details); a title with nothing cached isn't anime yet."""
    from app.library import build_library

    db = tmp_path / "l.db"
    init_db(db)
    d, _ = show("blue_box")
    files = []
    conn = sqlite3.connect(db)
    for tid, typ in ((207347, "tv"), (79744, "tv")):
        f = tmp_path / f"{tid}.mkv"
        f.write_bytes(b"x")
        files.append(f)
        conn.execute("INSERT INTO titles (tmdb_id, type, title) VALUES (?, ?, ?)",
                     (tid, typ, str(tid)))
        conn.execute("INSERT INTO downloads (title_id, type, season, episode, hash, file_path, "
                     "status, progress) VALUES (?, ?, 1, 1, 'h', ?, 'done', 1)",
                     (tid, typ, str(f)))
    conn.execute("INSERT INTO tmdb_cache (path, payload, created_at, ttl_seconds) "
                 "VALUES ('tv/207347', ?, 0, 1)", (json.dumps(d),))  # long expired: still counts
    conn.commit()
    conn.close()
    got = {t["tmdb_id"]: t["anime"] for t in build_library(str(db))["titles"]}
    assert got == {207347: True, 79744: False}


def test_library_show_without_a_titles_row_uses_the_cached_details(tmp_path):
    """Review 2026-12-10 §5: the offline lookup read a cache key nothing
    writes ("tv/{id}?append_to=external_ids"), so a downloaded show with no
    titles row lost its name and poster. TmdbClient caches show details
    under "tv/{id}" (Blue Box's real details here)."""
    from app.library import build_library

    db = tmp_path / "l.db"
    init_db(db)
    d, _ = show("blue_box")
    f = tmp_path / "bb.mkv"
    f.write_bytes(b"x")
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO downloads (title_id, type, season, episode, hash, file_path, "
                 "status, progress) VALUES (207347, 'tv', 1, 1, 'h', ?, 'done', 1)", (str(f),))
    conn.execute("INSERT INTO tmdb_cache (path, payload, created_at, ttl_seconds) "
                 "VALUES ('tv/207347', ?, 0, 1)", (json.dumps(d),))
    conn.commit()
    conn.close()
    [t] = build_library(str(db))["titles"]
    assert t["title"] == d["name"]
    assert t["anime"] is True


# -- shows TMDB numbers straight through (v0.5.0) -----------------------------
# Season counts and numbers from the owner's anime_survey.json (the specials'
# counts are made up):
# 8 of its 330 shows run on (Naruto's S2 is E53-104), the rest start each
# season at 1. One Piece and Shippuden are cut after their first seasons.

def _counts(seasons, last):
    return {"seasons": [{"season_number": n, "episode_count": c} for n, c in seasons.items()],
            "last_episode_to_air": {"season_number": last[0], "episode_number": last[1]}}


NARUTO = _counts({0: 5, 1: 52, 2: 52, 3: 54, 4: 62}, (4, 220))
HUNTER = _counts({1: 62, 2: 74, 3: 12}, (3, 148))
ONE_PIECE = _counts({1: 61, 2: 16, 3: 14, 4: 39}, (4, 130))
SHIPPUDEN = _counts({1: 32, 2: 21, 3: 18}, (3, 71))


def test_season_starts_of_shows_numbered_straight_through():
    assert S.season_starts(NARUTO) == {1: 1, 2: 53, 3: 105, 4: 159}
    assert S.season_starts(HUNTER) == {1: 1, 2: 63, 3: 137}
    assert S.season_starts(ONE_PIECE) == {1: 1, 2: 62, 3: 78, 4: 92}
    assert S.season_starts(SHIPPUDEN) == {1: 1, 2: 33, 3: 54}
    # Still running: part of the last season announced, or its newest
    # episode not counted yet.
    assert S.season_starts(_counts({1: 61, 2: 16, 3: 14, 4: 39}, (4, 101)))[4] == 92
    assert S.season_starts(_counts({1: 61, 2: 16, 3: 14, 4: 39}, (4, 131)))[4] == 92


def test_normal_shows_start_every_season_at_1():
    def normal(details):
        return set(S.season_starts(details).values()) <= {1}

    for name in FIX:
        assert normal(show(name)[0]), name
    # Every point in the run of real shows, with a count up to two behind
    # the last aired episode.
    for counts in ([25, 12, 13], [170, 26], [12, 13, 12], [13, 13, 13, 13], [59]):
        seasons = {0: 3, **{i + 1: c for i, c in enumerate(counts)}}
        for n, c in enumerate(counts, 1):
            for e in range(1, c + 3):
                assert normal(_counts(seasons, (n, e))), (counts, n, e)
    # S2E13 with 12 counted would also fit "S2 runs on from 12".
    assert normal(_counts({1: 12, 2: 12}, (2, 13)))
    # A number that fits neither way, one season, no count, nothing aired.
    assert normal(_counts({1: 100, 2: 20}, (2, 40)))
    assert normal(_counts({1: 10, 2: 20}, (2, 90)))
    assert normal(_counts({1: 10}, (1, 25)))
    assert normal(_counts({1: 12, 2: 0}, (2, 13)))
    assert normal({"seasons": [{"season_number": 1, "episode_count": 5}],
                   "last_episode_to_air": None})
    assert S.season_starts({}) == {}


def test_aired_and_absolute_numbers_when_numbers_run_on():
    aired = S.aired_episodes(NARUTO)
    assert len(aired) == 220 and [e for _, e in aired] == list(range(1, 221))
    assert aired[52] == (2, 53) and aired[-1] == (4, 220)
    # The number is the absolute one: S2E53 used to be searched as 105.
    assert S.absolute_number(NARUTO, 2, 53) == 53
    assert S.absolute_number(HUNTER, 3, 148) == 148
    assert S.episode_numbers(HUNTER, None, 2, 63) == {
        "tmdb": (2, 63), "display": (2, 63), "absolute": 63}
    # A row saved before v0.5.0: season 3's first episode.
    assert S.absolute_number(NARUTO, 3, 1) == 105
    # Normal shows: as before.
    spy = show("spy_x_family")[0]
    assert S.absolute_number(spy, 2, 1) == 26 and S.absolute_number(spy, 3, 13) == 50
    assert S.aired_episodes(spy)[25] == (2, 1) and len(S.aired_episodes(spy)) == 50


def test_a_seasons_group_is_usable_when_numbers_run_on():
    """Hunter x Hunter's real numbers in a group (its split is made up)."""
    eps = [(1, e) for e in range(1, 63)] + [(2, e) for e in range(63, 137)] \
        + [(3, e) for e in range(137, 149)]
    cuts = [eps[:26], eps[26:58], eps[58:100], eps[100:]]
    group = {"id": "g", "name": "Seasons", "type": 6, "groups": [
        {"name": f"Season {i}", "order": i, "episodes": [
            {"season_number": s, "episode_number": e, "order": o}
            for o, (s, e) in enumerate(cut)]} for i, cut in enumerate(cuts, 1)]}
    layout, missing = S.build_group_layout(HUNTER, group)
    assert missing == [] and layout_counts(layout) == [26, 32, 42, 48]
    assert S.auto_group(HUNTER, [group]) is group
    assert S.to_display(layout, 2, 63) == (3, 5)
    assert S.episode_numbers(HUNTER, layout, 2, 63)["absolute"] == 63
