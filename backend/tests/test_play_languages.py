"""Audio and subtitle languages on /play (v0.3.0 item 4).

Every /play sets mpv's alang/slang before loadfile: English by default, the
title's original language first for a non-English title (setting on by
default), from the cached TMDB details or, failing that, a short TMDB
lookup. Nothing here may stop playback.
"""

import json
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from app.db import init_db
from app.main import app
from app.mpv import MpvClient
from app.routers import play as play_router


class FakeMpv:
    def __init__(self):
        self.calls = []

    def ensure_running(self, screen=None, mode=None):
        pass

    def set_track_prefs(self, alang, slang):
        self.calls.append(("prefs", ",".join(alang), ",".join(slang)))
        return []

    def play(self, target):
        self.calls.append(("play", target))

    def wait_loaded(self, timeout=15.0):
        return True

    def set_position(self, s):
        pass

    def resume(self):
        pass

    def read_position(self):
        return {"time_pos": 0.0, "duration": 60.0, "pause": False}

    def is_alive(self):
        return True

    def stop(self):
        pass


def _cache(db, prefix, tmdb_id, original):
    conn = sqlite3.connect(db)
    payload = {"id": tmdb_id}
    if original is not ...:
        payload["original_language"] = original
    conn.execute("INSERT OR REPLACE INTO tmdb_cache (path, payload, created_at, ttl_seconds) "
                 "VALUES (?, ?, ?, ?)", (f"{prefix}/{tmdb_id}", json.dumps(payload),
                                         time.time() - 30 * 86400, 1))  # long expired
    conn.commit()
    conn.close()


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    init_db(db)
    fetched = []

    def fetch(client, tmdb_id, media_type):
        fetched.append((tmdb_id, media_type))
        raise RuntimeError("offline")
    monkeypatch.setattr(play_router, "_fetched_original_language", fetch)
    with TestClient(app) as client:
        fake = FakeMpv()
        app.state.mpv = fake
        app.state.db_path = db
        # No progress tracking here (the lifespan's shutdown still needs it).
        watcher, app.state.watcher = app.state.watcher, None
        try:
            yield client, fake, db, fetched
        finally:
            app.state.watcher = watcher


def _play(client, **title):
    r = client.post("/play", json={"url": "http://x/v.mkv", **title})
    assert r.status_code == 200
    return r


def _prefs(fake):
    return [c for c in fake.calls if c[0] == "prefs"]


def test_english_title_plays_english(env):
    client, fake, db, _ = env
    _cache(db, "tv", 1, "en")
    _play(client, title_id=1, type="tv", season=1, episode=1)
    assert _prefs(fake) == [("prefs", "en", "en")]
    # Set before the file loads: track choice happens at load.
    assert fake.calls.index(("prefs", "en", "en")) < fake.calls.index(("play", "http://x/v.mkv"))


def test_japanese_title_plays_japanese_then_english(env):
    client, fake, db, _ = env
    _cache(db, "tv", 2, "ja")
    _play(client, title_id=2, type="tv", season=1, episode=1)
    assert _prefs(fake) == [("prefs", "ja,en", "en")]


def test_setting_off_gives_english(env):
    client, fake, db, _ = env
    _cache(db, "tv", 3, "ko")
    assert client.put("/settings", json={"prefer_original_audio": ""}).status_code == 200
    _play(client, title_id=3, type="tv")
    assert _prefs(fake) == [("prefs", "en", "en")]


def test_cantonese_code_maps_to_chinese(env):
    client, fake, db, _ = env
    _cache(db, "movie", 4, "cn")
    _play(client, title_id=4, type="movie")
    assert _prefs(fake) == [("prefs", "zh,yue,en", "en")]


@pytest.mark.parametrize("original", ["xx", None, ...])
def test_no_language_gives_english(env, original):
    client, fake, db, _ = env
    _cache(db, "movie", 5, original)
    _play(client, title_id=5, type="movie")
    assert _prefs(fake) == [("prefs", "en", "en")]


def test_tmdb_failure_still_plays_english(env):
    client, fake, db, fetched = env
    _play(client, title_id=6, type="movie")          # not cached -> lookup fails
    assert fetched == [(6, "movie")]
    assert _prefs(fake) == [("prefs", "en", "en")]
    assert ("play", "http://x/v.mkv") in fake.calls


def test_a_fetched_language_is_used(env, monkeypatch):
    client, fake, db, _ = env
    monkeypatch.setattr(play_router, "_fetched_original_language", lambda c, i, t: "fr")
    _play(client, title_id=7, type="movie")
    assert _prefs(fake) == [("prefs", "fr,en", "en")]


def test_the_next_title_does_not_keep_the_last_ones_languages(env):
    client, fake, db, _ = env
    _cache(db, "tv", 8, "ko")
    _cache(db, "tv", 9, "en")
    _play(client, title_id=8, type="tv")
    _play(client, title_id=9, type="tv")
    assert _prefs(fake) == [("prefs", "ko,en", "en"), ("prefs", "en", "en")]


def test_old_frontend_without_a_title_gets_english(env):
    client, fake, db, fetched = env
    _play(client)
    assert _prefs(fake) == [("prefs", "en", "en")]
    assert fetched == []


def test_type_is_part_of_the_lookup(env):
    """tv 79744 and movie 79744 are different titles."""
    client, fake, db, _ = env
    _cache(db, "movie", 79744, "it")
    _cache(db, "tv", 79744, "en")
    _play(client, title_id=79744, type="tv")
    assert _prefs(fake) == [("prefs", "en", "en")]


def test_chosen_languages_are_used(env):
    client, fake, db, _ = env
    _cache(db, "movie", 10, "ja")
    r = client.put("/settings", json={"audio_lang": "es", "sub_lang": "fr"})
    assert r.status_code == 200
    _play(client, title_id=10, type="movie")
    assert _prefs(fake) == [("prefs", "ja,es", "fr")]


def test_original_same_as_audio_language_is_not_doubled(env):
    client, fake, db, _ = env
    _cache(db, "movie", 11, "es")
    client.put("/settings", json={"audio_lang": "es"})
    _play(client, title_id=11, type="movie")
    assert _prefs(fake) == [("prefs", "es", "en")]


# --- MpvClient.set_track_prefs -------------------------------------------

class _Recorder(MpvClient):
    def __init__(self, refuse=()):
        self.sent = []
        self._refuse = set(refuse)

    def command(self, cmd, timeout=10.0):
        self.sent.append(cmd)
        return {"error": "property unavailable" if cmd[1] in self._refuse else "success"}


def test_set_track_prefs_sends_all_four_properties():
    m = _Recorder()
    assert m.set_track_prefs(["ja", "en"], ["en"]) == []
    assert m.sent == [
        ["set_property", "alang", "ja,en"],
        ["set_property", "slang", "en"],
        ["set_property", "subs-with-matching-audio", "forced"],
        ["set_property", "subs-fallback", "no"],
    ]


def test_set_track_prefs_reports_refused_properties():
    m = _Recorder(refuse={"subs-fallback"})
    assert m.set_track_prefs(["en"], ["en"]) == ["subs-fallback"]
    assert len(m.sent) == 4  # the rest still sent


# --- Settings --------------------------------------------------------------

def test_language_settings_defaults_and_validation(env):
    client, *_ = env
    s = client.get("/settings").json()
    assert (s["audio_lang"], s["sub_lang"], s["prefer_original_audio"]) == ("en", "en", True)
    assert {"code": "ja", "name": "Japanese"} in s["languages"]
    assert client.put("/settings", json={"audio_lang": "klingon"}).status_code == 400
    assert client.put("/settings", json={"sub_lang": "xx"}).status_code == 400
    assert client.put("/settings", json={"prefer_original_audio": "yes"}).status_code == 400


def test_play_button_settings_defaults_and_validation(env):
    client, *_ = env
    s = client.get("/settings").json()
    assert (s["play_button"], s["play_fallback"]) == ("top", "list")
    assert client.put("/settings", json={"play_button": "auto"}).status_code == 400
    assert client.put("/settings", json={"play_fallback": "skip"}).status_code == 400
    r = client.put("/settings", json={"play_button": "list", "play_fallback": "next"})
    assert (r.json()["play_button"], r.json()["play_fallback"]) == ("list", "next")


# --- The real lookup, from /play's worker thread ---------------------------

class _AsyncTmdb:
    def __init__(self, original, delay=0.0):
        self.original, self.delay, self.calls = original, delay, []

    async def title_typed(self, tmdb_id, media_type):
        import anyio
        self.calls.append((tmdb_id, media_type))
        if self.delay:
            await anyio.sleep(self.delay)
        return {"id": tmdb_id, "original_language": self.original}


@pytest.fixture
def real_lookup(tmp_path):
    db = str(tmp_path / "t.db")
    init_db(db)
    with TestClient(app) as client:
        fake = FakeMpv()
        saved = (app.state.watcher, app.state.tmdb_client)
        app.state.mpv, app.state.db_path, app.state.watcher = fake, db, None
        try:
            yield client, fake
        finally:
            app.state.watcher, app.state.tmdb_client = saved


def test_uncached_title_asks_tmdb_from_the_worker_thread(real_lookup):
    client, fake = real_lookup
    app.state.tmdb_client = _AsyncTmdb("de")
    _play(client, title_id=12, type="movie")
    assert app.state.tmdb_client.calls == [(12, "movie")]
    assert _prefs(fake) == [("prefs", "de,en", "en")]


def test_a_slow_tmdb_does_not_hold_up_playback(real_lookup, monkeypatch):
    client, fake = real_lookup
    monkeypatch.setattr(play_router, "_LOOKUP_TIMEOUT_S", 0.2)
    app.state.tmdb_client = _AsyncTmdb("de", delay=30)
    start = time.monotonic()
    _play(client, title_id=13, type="movie")
    assert time.monotonic() - start < 10
    assert _prefs(fake) == [("prefs", "en", "en")]
