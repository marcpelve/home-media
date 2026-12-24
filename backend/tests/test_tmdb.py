"""TMDB router tests using httpx.MockTransport (no real API calls)."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import init_db
from app.tmdb import TmdbClient
from app.routers.tmdb import router as tmdb_router


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

MOCK_TOKEN = "test_bearer_token"

# Standard mock payloads
# popularity is set >= MIN_POPULARITY (1.0) so /tmdb/search's popularity filter
# keeps them (real TMDB search results always carry a popularity field).
SEARCH_MOVIE = {"results": [{"id": 1, "title": "Movie A", "popularity": 5.0}]}
SEARCH_TV = {"results": [{"id": 2, "title": "Show B", "popularity": 5.0}]}
TRENDING = {"results": [{"id": 10, "title": "Trending"}]}
GENRE_MOVIE = {"genres": [{"id": 1, "name": "Drama"}]}
GENRE_TV = {"genres": [{"id": 2, "name": "Comedy"}]}
TITLE_DETAILS = {"id": 55, "title": "Some Movie", "poster_path": "/abc.jpg"}
TV_DETAILS = {
    "id": 77,
    "name": "Some Show",
    "first_air_date": "2016-01-11",
    "external_ids": {"imdb_id": "tt123"},
}
REVIEWS = {"results": [{"id": 99, "content": "Great!"}]}


def _make_handler(calls: list, payloads: dict[str, httpx.Response]):
    """Build a MockTransport handler that records calls and serves canned responses."""
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        # Match by path suffix
        path = str(request.url.path)
        for key, resp in payloads.items():
            if path.endswith(key):
                return resp
        return httpx.Response(404, json={"status_message": "Not found"})
    return handler


@pytest.fixture
def tmdb_app(tmp_path: Path):
    """Create a FastAPI app with a TmdbClient backed by MockTransport."""
    db_path = tmp_path / "test_tmdb.db"
    init_db(db_path)

    calls: list[httpx.Request] = []
    payloads: dict[str, httpx.Response] = {
        "/search/movie": httpx.Response(200, json=SEARCH_MOVIE),
        "/search/tv": httpx.Response(200, json=SEARCH_TV),
        "/trending/all/week": httpx.Response(200, json=TRENDING),
        "/genre/list/movie": httpx.Response(200, json=GENRE_MOVIE),
        "/genre/list/tv": httpx.Response(200, json=GENRE_TV),
        "/movie/55": httpx.Response(200, json=TITLE_DETAILS),
        "/movie/55/external_ids": httpx.Response(200, json={"imdb_id": "tt55"}),
        "/tv/77": httpx.Response(200, json=TV_DETAILS),
        "/tv/77/external_ids": httpx.Response(200, json={"imdb_id": "tt123"}),
        "/movie/55/reviews": httpx.Response(200, json=REVIEWS),
        "/movie/popular": httpx.Response(
            200, json={"results": [{"id": 20, "title": "Pop Movie"}]}
        ),
        "/tv/popular": httpx.Response(
            200, json={"results": [{"id": 21, "name": "Pop Show"}]}
        ),
        "/discover/movie": httpx.Response(
            200, json={"results": [{"id": 30, "title": "New Movie"}]}
        ),
        "/discover/tv": httpx.Response(
            200, json={"results": [{"id": 31, "name": "New Show"}]}
        ),
        # id 99 exists as BOTH a movie (no poster) and a tv show (has a
        # poster) - TMDB shares numeric ids across media types.
        "/movie/99": httpx.Response(
            200, json={"id": 99, "title": "Movie 99", "poster_path": None}
        ),
        "/movie/99/external_ids": httpx.Response(200, json={"imdb_id": "tt99m"}),
        "/tv/99": httpx.Response(
            200, json={"id": 99, "name": "Show 99", "poster_path": "/tvposter.jpg"}
        ),
        "/tv/99/external_ids": httpx.Response(200, json={"imdb_id": "tt99t"}),
        "/t/p/w342/tvposter.jpg": httpx.Response(200, content=b"fake-bytes"),
    }

    transport = httpx.MockTransport(_make_handler(calls, payloads))
    http_client = httpx.AsyncClient(
        base_url="https://api.themoviedb.org/3",
        headers={"Authorization": f"Bearer {MOCK_TOKEN}"},
        params={"language": "en-US"},
        transport=transport,
    )

    client = TmdbClient(
        token=MOCK_TOKEN,
        db_path=db_path,
        poster_dir=tmp_path / "posters",
        client=http_client,
    )

    app = FastAPI()
    app.state.tmdb_client = client
    app.include_router(tmdb_router)

    with TestClient(app) as tc:
        yield {"client": tc, "calls": calls, "http": http_client}


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_bearer_header_sent(tmdb_app):
    """The client sends the Bearer token on API requests."""
    tc: TestClient = tmdb_app["client"]
    calls: list[httpx.Request] = tmdb_app["calls"]

    tc.get("/tmdb/home")

    assert len(calls) >= 1
    auth_header = calls[0].headers.get("authorization")
    assert auth_header == f"Bearer {MOCK_TOKEN}"


def test_cache_hit_no_second_call(tmdb_app):
    """A second request for the same path is served from cache (no new HTTP call)."""
    tc: TestClient = tmdb_app["client"]
    calls: list[httpx.Request] = tmdb_app["calls"]

    tc.get("/tmdb/home")
    first_call_count = len(calls)

    tc.get("/tmdb/home")
    assert len(calls) == first_call_count, "Cache hit should not trigger a new HTTP call"


def test_cache_expiry_refetches(tmp_path: Path):
    """After TTL expires, the client refetches from the API."""
    import asyncio
    import sqlite3

    db_path = tmp_path / "expiry.db"
    init_db(db_path)

    calls: list[httpx.Request] = []
    payloads = {
        "/trending/all/week": httpx.Response(200, json=TRENDING),
    }
    transport = httpx.MockTransport(_make_handler(calls, payloads))
    http_client = httpx.AsyncClient(
        base_url="https://api.themoviedb.org/3",
        headers={"Authorization": f"Bearer {MOCK_TOKEN}"},
        transport=transport,
    )

    client = TmdbClient(
        token=MOCK_TOKEN,
        db_path=db_path,
        client=http_client,
    )

    async def run():
        # First fetch - populates cache
        data1 = await client.home()
        assert data1 == TRENDING
        assert len(calls) == 1

        # Manually expire the cache entry
        conn = sqlite3.connect(str(db_path))
        conn.execute("UPDATE tmdb_cache SET created_at = created_at - 200000")
        conn.commit()
        conn.close()

        # Second fetch - should refetch
        data2 = await client.home()
        assert data2 == TRENDING
        assert len(calls) == 2
        await http_client.aclose()

    asyncio.run(run())


def test_search_endpoint_shape(tmdb_app):
    """GET /tmdb/search returns {movie: [...], tv: [...]}."""
    tc: TestClient = tmdb_app["client"]
    resp = tc.get("/tmdb/search", params={"q": "test"})
    assert resp.status_code == 200
    data = resp.json()
    assert "movie" in data
    assert "tv" in data
    assert data["movie"] == [SEARCH_MOVIE["results"][0]]
    assert data["tv"] == [SEARCH_TV["results"][0]]


def test_home_endpoint_shape(tmdb_app):
    """GET /tmdb/home returns the trending payload."""
    tc: TestClient = tmdb_app["client"]
    resp = tc.get("/tmdb/home")
    assert resp.status_code == 200
    data = resp.json()
    assert data == TRENDING


def test_categories_endpoint_shape(tmdb_app):
    """GET /tmdb/categories returns {movie: [...], tv: [...]}."""
    tc: TestClient = tmdb_app["client"]
    resp = tc.get("/tmdb/categories")
    assert resp.status_code == 200
    data = resp.json()
    assert data == {"movie": GENRE_MOVIE["genres"], "tv": GENRE_TV["genres"]}


def test_title_endpoint_shape(tmdb_app):
    """GET /tmdb/title/{id} returns details with _type field."""
    tc: TestClient = tmdb_app["client"]
    resp = tc.get("/tmdb/title/55")
    assert resp.status_code == 200
    data = resp.json()
    assert data["id"] == 55
    assert data["title"] == "Some Movie"
    assert data["_type"] == "movie"


def test_title_tv_endpoint_fetches_external_ids(tmdb_app):
    """GET /tmdb/title/{id} for a TV show pulls imdb_id from the dedicated
    external_ids endpoint (the detail response omits it and append_to is
    not reliably populated for tv)."""
    tc: TestClient = tmdb_app["client"]
    calls: list[httpx.Request] = tmdb_app["calls"]

    before = len(calls)
    resp = tc.get("/tmdb/title/77")
    assert resp.status_code == 200
    data = resp.json()
    assert data["_type"] == "tv"
    assert data["name"] == "Some Show"
    # imdb_id is filled from the dedicated external_ids endpoint
    assert data.get("imdb_id") == "tt123"

    # A dedicated /tv/77/external_ids request was made (not append_to)
    ext_calls = [c for c in calls[before:] if str(c.url.path).endswith("/tv/77/external_ids")]
    assert ext_calls, "expected a tv/77/external_ids request"


def test_reviews_endpoint_shape(tmdb_app):
    """GET /tmdb/reviews/{id} returns {results: [...], type: 'movie'}."""
    tc: TestClient = tmdb_app["client"]
    resp = tc.get("/tmdb/reviews/55")
    assert resp.status_code == 200
    data = resp.json()
    assert data["results"] == [REVIEWS["results"][0]]
    assert data["type"] == "movie"


def test_popular_endpoint_shape(tmdb_app):
    """GET /tmdb/popular returns {movie: [...], tv: [...]}."""
    tc: TestClient = tmdb_app["client"]
    resp = tc.get("/tmdb/popular")
    assert resp.status_code == 200
    data = resp.json()
    assert data["movie"] == [{"id": 20, "title": "Pop Movie"}]
    assert data["tv"] == [{"id": 21, "name": "Pop Show"}]


def test_latest_endpoint_shape(tmdb_app):
    """GET /tmdb/latest returns {movie: [...], tv: [...]} via /discover,
    filtered to a recent window (no upcoming/future titles)."""
    tc: TestClient = tmdb_app["client"]
    calls: list[httpx.Request] = tmdb_app["calls"]
    resp = tc.get("/tmdb/latest")
    assert resp.status_code == 200
    data = resp.json()
    assert data["movie"] == [{"id": 30, "title": "New Movie"}]
    assert data["tv"] == [{"id": 31, "name": "New Show"}]
    # The discover calls must use a recent window (date lte today) so upcoming
    # titles with future dates are excluded, and a popularity sort (the
    # primary_release_date sort ignores the date filters).
    movie_calls = [c for c in calls if str(c.url.path).endswith("/discover/movie")]
    assert movie_calls, "expected a discover/movie request"
    mp = movie_calls[0].url.params
    assert mp.get("release_date.lte"), "expected release_date.lte on discover/movie"
    assert mp.get("release_date.gte"), "expected release_date.gte on discover/movie"
    tv_calls = [c for c in calls if str(c.url.path).endswith("/discover/tv")]
    assert tv_calls, "expected a discover/tv request"
    tp = tv_calls[0].url.params
    assert tp.get("first_air_date.lte"), "expected first_air_date.lte on discover/tv"
    assert tp.get("first_air_date.gte"), "expected first_air_date.gte on discover/tv"


def test_poster_endpoint_type_aware(tmdb_app):
    """GET /tmdb/poster/{id}?type=tv resolves the tv show's poster, not the
    colliding movie (TMDB shares numeric ids across media types)."""
    tc: TestClient = tmdb_app["client"]
    # With type=tv, the tv show (id 99) has a poster -> 200 with the bytes.
    resp = tc.get("/tmdb/poster/99", params={"type": "tv"})
    assert resp.status_code == 200
    assert resp.content == b"fake-bytes"
    # With type=movie, the movie (id 99) has no poster -> 404.
    resp2 = tc.get("/tmdb/poster/99", params={"type": "movie"})
    assert resp2.status_code == 404


# ---------------------------------------------------------------------------
# In-app auth (API token in the settings table)
# ---------------------------------------------------------------------------

VALID_TMDB_TOKEN = "valid_tmdb_token"


def _tmdb_auth_handler(calls: list, valid_token: str):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if str(request.url.path).endswith("/configuration"):
            if request.headers.get("authorization") == f"Bearer {valid_token}":
                return httpx.Response(200, json={"image": {"base_path": "/x"}})
            return httpx.Response(401, json={"status_code": 401})
        return httpx.Response(404, json={})
    return handler


@pytest.fixture
def tmdb_auth_app(tmp_path: Path):
    import asyncio

    db_path = tmp_path / "auth.db"
    init_db(db_path)
    calls: list[httpx.Request] = []
    transport = httpx.MockTransport(_tmdb_auth_handler(calls, VALID_TMDB_TOKEN))
    http_client = httpx.AsyncClient(
        base_url="https://api.themoviedb.org/3", transport=transport
    )
    # Start with no .env token so the settings key is the only source.
    client = TmdbClient(token="", db_path=db_path, client=http_client)
    app = FastAPI()
    app.state.tmdb_client = client
    app.include_router(tmdb_router)
    with TestClient(app) as tc:
        yield {"client": tc, "tmdb": client, "calls": calls, "http": http_client}
    asyncio.run(http_client.aclose())


def test_tmdb_status_not_configured(tmdb_auth_app):
    tc = tmdb_auth_app["client"]
    r = tc.get("/tmdb/status")
    assert r.status_code == 200
    assert r.json() == {"configured": False}


def test_tmdb_data_endpoints_503_when_unconfigured(tmdb_auth_app):
    """Data endpoints return 503 (not a raw 500) when no TMDB token is set."""
    tc = tmdb_auth_app["client"]
    for path in ["/tmdb/home", "/tmdb/popular", "/tmdb/latest", "/tmdb/categories"]:
        r = tc.get(path)
        assert r.status_code == 503, f"{path}: expected 503, got {r.status_code}"
        assert r.json()["detail"] == "TMDB not configured"


def test_tmdb_auth_valid_stores_key(tmdb_auth_app):
    tc = tmdb_auth_app["client"]
    tmdb = tmdb_auth_app["tmdb"]
    r = tc.post("/tmdb/auth", json={"key": VALID_TMDB_TOKEN})
    assert r.status_code == 200
    assert r.json() == {"configured": True}
    assert tmdb.get_key() == VALID_TMDB_TOKEN
    assert tc.get("/tmdb/status").json() == {"configured": True}


def test_tmdb_auth_invalid_rejected(tmdb_auth_app):
    tc = tmdb_auth_app["client"]
    tmdb = tmdb_auth_app["tmdb"]
    r = tc.post("/tmdb/auth", json={"key": "wrong_key"})
    assert r.status_code == 401
    # Nothing stored on failure.
    assert tmdb.get_key() is None


def test_tmdb_auth_empty_rejected(tmdb_auth_app):
    tc = tmdb_auth_app["client"]
    r = tc.post("/tmdb/auth", json={"key": "   "})
    assert r.status_code == 400


def test_tmdb_auth_clear(tmdb_auth_app):
    tc = tmdb_auth_app["client"]
    tmdb = tmdb_auth_app["tmdb"]
    tc.post("/tmdb/auth", json={"key": VALID_TMDB_TOKEN})
    r = tc.delete("/tmdb/auth")
    assert r.status_code == 200
    assert r.json() == {"configured": False}
    assert tmdb.get_key() is None


def test_tmdb_settings_key_overrides_env_token(tmp_path: Path):
    """A key saved in-app wins over the .env-supplied token."""
    import asyncio

    db_path = tmp_path / "prec.db"
    init_db(db_path)
    calls: list[httpx.Request] = []
    payloads = {"/trending/all/week": httpx.Response(200, json=TRENDING)}
    transport = httpx.MockTransport(_make_handler(calls, payloads))
    http_client = httpx.AsyncClient(
        base_url="https://api.themoviedb.org/3", transport=transport
    )
    client = TmdbClient(token="env_token", db_path=db_path, client=http_client)
    client.set_key("settings_token")
    assert client._effective_key() == "settings_token"
    assert client.is_configured() is True

    async def run():
        return await client.home()

    asyncio.run(run())
    # The request carried the settings key, not the env token.
    assert calls[0].headers.get("authorization") == "Bearer settings_token"
    asyncio.run(http_client.aclose())


# ---------------------------------------------------------------------------
# Airing shows: shorter cache (12 h) for tv details + seasons
# ---------------------------------------------------------------------------

from datetime import date, timedelta  # noqa: E402

from app.tmdb import (  # noqa: E402
    TTL_AIRING,
    TTL_DETAILS,
    airing_ttl,
    season_ttl,
)

HOUR = 3600


def _airing_client(tmp_path: Path, payloads: dict):
    """A TmdbClient on a MockTransport; returns (client, calls, db_path)."""
    db_path = tmp_path / "airing.db"
    init_db(db_path)
    calls: list[httpx.Request] = []
    transport = httpx.MockTransport(
        _make_handler(calls, {k: httpx.Response(200, json=v) for k, v in payloads.items()})
    )
    http_client = httpx.AsyncClient(
        base_url="https://api.themoviedb.org/3", transport=transport
    )
    client = TmdbClient(token=MOCK_TOKEN, db_path=db_path, client=http_client)
    return client, calls, db_path


def _age_row(db_path: Path, path: str, hours: float, ttl: int | None = None) -> None:
    """Make a cache row `hours` old (fake clock via created_at), optionally
    overwriting its stored ttl."""
    import sqlite3

    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "UPDATE tmdb_cache SET created_at = ? WHERE path = ?",
        (time.time() - hours * HOUR, path),
    )
    if ttl is not None:
        conn.execute("UPDATE tmdb_cache SET ttl_seconds = ? WHERE path = ?", (ttl, path))
    conn.commit()
    conn.close()


def _stored_ttl(db_path: Path, path: str) -> int:
    import sqlite3

    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT ttl_seconds FROM tmdb_cache WHERE path = ?", (path,)
        ).fetchone()[0]
    finally:
        conn.close()


def _detail_calls(calls: list, suffix: str) -> int:
    return sum(1 for r in calls if r.url.path.endswith(suffix))


def test_airing_ttl_rules():
    assert airing_ttl({"status": "Returning Series"}) == TTL_AIRING
    assert airing_ttl({"status": "In Production"}) == TTL_AIRING
    assert airing_ttl({"status": "Planned"}) == TTL_AIRING
    assert airing_ttl({"status": "Pilot"}) == TTL_AIRING
    assert airing_ttl({"status": "Ended", "next_episode_to_air": {"id": 1}}) == TTL_AIRING
    assert airing_ttl({"status": "Ended", "next_episode_to_air": None}) == TTL_DETAILS
    assert airing_ttl({"status": "Canceled"}) == TTL_DETAILS
    assert airing_ttl({}) == TTL_DETAILS


def test_season_ttl_rules():
    today = date(2026, 12, 8)
    old = {"air_date": "2020-01-01"}
    assert season_ttl({"episodes": [old, old]}, today) == TTL_DETAILS
    # future episode
    assert season_ttl({"episodes": [old, {"air_date": "2027-01-05"}]}, today) == TTL_AIRING
    # undated episode
    assert season_ttl({"episodes": [old, {"air_date": None}]}, today) == TTL_AIRING
    assert season_ttl({"episodes": [old, {}]}, today) == TTL_AIRING
    # aired within the last 14 days (and on the boundary)
    recent = (today - timedelta(days=14)).isoformat()
    assert season_ttl({"episodes": [old, {"air_date": recent}]}, today) == TTL_AIRING
    older = (today - timedelta(days=15)).isoformat()
    assert season_ttl({"episodes": [old, {"air_date": older}]}, today) == TTL_DETAILS
    # announced season with no episodes yet
    assert season_ttl({"episodes": []}, today) == TTL_AIRING


def test_returning_series_13h_old_refetches(tmp_path: Path):
    import asyncio

    details = {"id": 500, "name": "Airing", "status": "Returning Series"}
    client, calls, db_path = _airing_client(
        tmp_path, {"/tv/500": details, "/tv/500/external_ids": {"imdb_id": "tt500"}}
    )

    async def run():
        await client.title_typed(500, "tv")
        assert _detail_calls(calls, "/tv/500") == 1
        assert _stored_ttl(db_path, "tv/500") == TTL_AIRING
        # The IMDb id never changes: external_ids keeps the long TTL.
        assert _stored_ttl(db_path, "tv/500/external_ids") == TTL_DETAILS
        _age_row(db_path, "tv/500", 13)
        _age_row(db_path, "tv/500/external_ids", 13)
        await client.title_typed(500, "tv")
        assert _detail_calls(calls, "/tv/500") == 2
        assert _detail_calls(calls, "/tv/500/external_ids") == 1
        await client._client.aclose()

    asyncio.run(run())


def test_ended_series_13h_old_is_cache_hit(tmp_path: Path):
    import asyncio

    details = {"id": 501, "name": "Done", "status": "Ended", "next_episode_to_air": None}
    client, calls, db_path = _airing_client(
        tmp_path, {"/tv/501": details, "/tv/501/external_ids": {"imdb_id": "tt501"}}
    )

    async def run():
        await client.title_typed(501, "tv")
        assert _stored_ttl(db_path, "tv/501") == TTL_DETAILS
        _age_row(db_path, "tv/501", 13)
        await client.title_typed(501, "tv")
        assert _detail_calls(calls, "/tv/501") == 1
        await client._client.aclose()

    asyncio.run(run())


def test_preexisting_7day_row_for_airing_show_treated_as_12h(tmp_path: Path):
    """A row cached with the 7-day TTL before this change shortens at once."""
    import asyncio

    details = {"id": 502, "name": "Airing", "status": "Returning Series"}
    client, calls, db_path = _airing_client(
        tmp_path, {"/tv/502": details, "/tv/502/external_ids": {"imdb_id": "tt502"}}
    )

    async def run():
        await client.title_typed(502, "tv")
        # Pretend it was written by the old code: stored ttl = 7 days.
        _age_row(db_path, "tv/502", 11, ttl=TTL_DETAILS)
        await client.title_typed(502, "tv")
        assert _detail_calls(calls, "/tv/502") == 1  # 11 h: still fresh
        _age_row(db_path, "tv/502", 13, ttl=TTL_DETAILS)
        await client.title_typed(502, "tv")
        assert _detail_calls(calls, "/tv/502") == 2  # 13 h: refetched
        assert _stored_ttl(db_path, "tv/502") == TTL_AIRING
        await client._client.aclose()

    asyncio.run(run())


def test_movie_details_keep_long_ttl(tmp_path: Path):
    """Movies are unchanged, even if the payload has a tv-like status."""
    import asyncio

    details = {"id": 503, "title": "Film", "status": "In Production", "imdb_id": "tt503"}
    client, calls, db_path = _airing_client(tmp_path, {"/movie/503": details})

    async def run():
        await client.title_typed(503, "movie")
        assert _stored_ttl(db_path, "movie/503") == TTL_DETAILS
        _age_row(db_path, "movie/503", 13)
        await client.title_typed(503, "movie")
        assert _detail_calls(calls, "/movie/503") == 1
        await client._client.aclose()

    asyncio.run(run())


def test_season_with_future_episode_uses_12h(tmp_path: Path):
    import asyncio

    future = (date.today() + timedelta(days=30)).isoformat()
    season = {"episodes": [{"episode_number": 1, "air_date": "2001-05-08"},
                           {"episode_number": 2, "air_date": future}]}
    client, calls, db_path = _airing_client(tmp_path, {"/tv/600/season/2": season})

    async def run():
        await client.season_episodes(600, 2)
        assert _stored_ttl(db_path, "tv/600/season/2") == TTL_AIRING
        _age_row(db_path, "tv/600/season/2", 11)
        await client.season_episodes(600, 2)
        assert len(calls) == 1
        _age_row(db_path, "tv/600/season/2", 13)
        await client.season_episodes(600, 2)
        assert len(calls) == 2
        await client._client.aclose()

    asyncio.run(run())


def test_all_past_season_uses_7_days(tmp_path: Path):
    import asyncio

    season = {"episodes": [{"episode_number": 1, "air_date": "2001-05-08"},
                           {"episode_number": 2, "air_date": "2001-05-15"}]}
    client, calls, db_path = _airing_client(tmp_path, {"/tv/601/season/1": season})

    async def run():
        await client.season_episodes(601, 1)
        assert _stored_ttl(db_path, "tv/601/season/1") == TTL_DETAILS
        _age_row(db_path, "tv/601/season/1", 13)
        await client.season_episodes(601, 1)
        assert len(calls) == 1
        _age_row(db_path, "tv/601/season/1", 7 * 24 + 1)
        await client.season_episodes(601, 1)
        assert len(calls) == 2
        await client._client.aclose()

    asyncio.run(run())


def test_expired_airing_row_offline_uses_the_saved_copy_and_logs(tmp_path: Path, caplog):
    """Offline with an expired row: the saved copy is used (until v0.4.5 it
    raised, and the show dropped out of Continue Watching), and the failure
    is logged. Something never saved still raises."""
    import asyncio
    import logging

    db_path = tmp_path / "offline.db"
    init_db(db_path)
    state = {"online": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if not state["online"]:
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(200, json={"id": 504, "status": "Returning Series", "imdb_id": "tt504"})

    http_client = httpx.AsyncClient(
        base_url="https://api.themoviedb.org/3", transport=httpx.MockTransport(handler)
    )
    client = TmdbClient(token=MOCK_TOKEN, db_path=db_path, client=http_client)

    async def run():
        await client.title_typed(504, "tv")
        _age_row(db_path, "tv/504", 13)
        state["online"] = False
        with caplog.at_level(logging.WARNING, logger="app.tmdb"):
            assert (await client.title_typed(504, "tv"))["id"] == 504
            with pytest.raises(httpx.ConnectError):
                await client.title_typed(505, "tv")
        assert any("tv/504" in r.getMessage() for r in caplog.records)
        await http_client.aclose()

    asyncio.run(run())


def test_anime_endpoint_rows_and_filters(tmdb_app):
    """GET /tmdb/anime (v0.4.2): the Anime tab's rows from /discover, each
    request limited to Animation in Japanese (as seasons.is_anime)."""
    tc: TestClient = tmdb_app["client"]
    calls: list[httpx.Request] = tmdb_app["calls"]
    resp = tc.get("/tmdb/anime")
    assert resp.status_code == 200
    data = resp.json()
    assert data["airing"] == [{"id": 31, "name": "New Show"}]
    for row in ("popular", "new", "top"):
        assert data[row] == {"movie": [{"id": 30, "title": "New Movie"}],
                             "tv": [{"id": 31, "name": "New Show"}]}, row
    discover = [c.url.params for c in calls if "/discover/" in str(c.url.path)]
    assert len(discover) == 7
    assert all(p.get("with_genres") == "16" and p.get("with_original_language") == "ja"
               for p in discover)
    tv = [p for c, p in zip([c for c in calls if "/discover/" in str(c.url.path)], discover)
          if str(c.url.path).endswith("/discover/tv")]
    assert any(p.get("air_date.gte") and p.get("air_date.lte") for p in tv), "airing"
    assert any(p.get("first_air_date.gte") for p in tv), "new shows"
    assert any(p.get("sort_by") == "vote_average.desc" and p.get("vote_count.gte") == "300"
               for p in tv), "top rated, with enough votes"


def test_anime_endpoint_survives_one_failed_row(tmp_path: Path):
    """Review 2026-12-10 §2: one failed discover call (here the two Top
    Rated ones, HTTP 503) empties only its own row, not the whole tab."""
    db_path = tmp_path / "anime_fail.db"
    init_db(db_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("sort_by") == "vote_average.desc":
            return httpx.Response(503, json={"status_message": "Service unavailable"})
        if str(request.url.path).endswith("/discover/movie"):
            return httpx.Response(200, json={"results": [{"id": 372058, "title": "Your Name."}]})
        return httpx.Response(200, json={"results": [{"id": 209867, "name": "Frieren: Beyond Journey's End"}]})

    http_client = httpx.AsyncClient(
        base_url="https://api.themoviedb.org/3", transport=httpx.MockTransport(handler))
    app = FastAPI()
    app.state.tmdb_client = TmdbClient(token=MOCK_TOKEN, db_path=db_path, client=http_client)
    app.include_router(tmdb_router)
    with TestClient(app) as tc:
        resp = tc.get("/tmdb/anime")
    assert resp.status_code == 200
    data = resp.json()
    assert data["top"] == {"movie": [], "tv": []}
    assert data["airing"] == [{"id": 209867, "name": "Frieren: Beyond Journey's End"}]
    assert data["popular"]["movie"] == [{"id": 372058, "title": "Your Name."}]
    assert data["new"]["tv"] == [{"id": 209867, "name": "Frieren: Beyond Journey's End"}]


# ---------------------------------------------------------------------------
# Posters, backdrops and stills (review 2026-11-28 §3.7 and §4)
# ---------------------------------------------------------------------------

def _image_app(tmp_path: Path, answer):
    """An app whose image server answers with answer(request)."""
    db_path = tmp_path / "images.db"
    init_db(db_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "image.tmdb.org":
            return answer(request)
        return httpx.Response(200, json={"id": 55, "title": "Some Movie", "imdb_id": "tt55",
                                         "poster_path": "/p.jpg", "backdrop_path": "/b.jpg"})

    http_client = httpx.AsyncClient(
        base_url="https://api.themoviedb.org/3",
        # As TmdbClient's own client: sent with every request by default.
        headers={"Authorization": f"Bearer {MOCK_TOKEN}"},
        transport=httpx.MockTransport(handler))
    app = FastAPI()
    app.state.tmdb_client = TmdbClient(token=MOCK_TOKEN, db_path=db_path,
                                       poster_dir=tmp_path / "posters", client=http_client)
    app.include_router(tmdb_router)
    return app


IMAGE_URLS = ["/tmdb/poster/55?type=movie", "/tmdb/backdrop/55?type=movie",
              "/tmdb/image?path=/still.jpg&key=55-s1e1"]


@pytest.mark.parametrize("url", IMAGE_URLS)
def test_image_requests_carry_no_token(tmp_path: Path, url: str):
    seen: list[httpx.Request] = []

    def answer(request):
        seen.append(request)
        return httpx.Response(200, content=b"jpeg")

    with TestClient(_image_app(tmp_path, answer)) as tc:
        assert tc.get(url).content == b"jpeg"
    assert len(seen) == 1
    assert "authorization" not in seen[0].headers


@pytest.mark.parametrize("url", IMAGE_URLS)
@pytest.mark.parametrize("failure", ["offline", "404"])
def test_image_that_cant_be_fetched(tmp_path: Path, url: str, failure: str):
    """Never saved: a plain 404 (it was an exception, so a 500 and a
    traceback in backend.log per poster). Saved but due for a refresh: the
    saved copy, as with TMDB's other answers."""
    import os

    state = {"up": False}

    def answer(request):
        if state["up"]:
            return httpx.Response(200, content=b"jpeg")
        if failure == "offline":
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(404)

    with TestClient(_image_app(tmp_path, answer)) as tc:
        assert tc.get(url).status_code == 404
        state["up"] = True
        assert tc.get(url).content == b"jpeg"
        state["up"] = False
        (saved,) = (tmp_path / "posters").iterdir()
        os.utime(saved, (1, 1))  # long past TTL_POSTER
        resp = tc.get(url)
        assert (resp.status_code, resp.content) == (200, b"jpeg")


def test_image_cut_off_while_saving_is_not_served(tmp_path: Path, monkeypatch):
    """A write that stops halfway (the disk is full here; a crash does the
    same) used to leave half a poster, served for the next 6 months."""
    real_write = Path.write_bytes
    state = {"full": True}

    def write_bytes(self, data):
        if not state["full"]:
            return real_write(self, data)
        real_write(self, data[: len(data) // 2])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    app = _image_app(tmp_path, lambda request: httpx.Response(200, content=b"whole jpeg"))
    with TestClient(app, raise_server_exceptions=False) as tc:
        assert tc.get(IMAGE_URLS[0]).status_code != 200
        assert list((tmp_path / "posters").iterdir()) == []
        state["full"] = False
        assert tc.get(IMAGE_URLS[0]).content == b"whole jpeg"


@pytest.mark.parametrize("key", ["../outside", "sub/x", "/tmp/hm-outside"])
def test_images_stay_in_the_poster_folder(tmp_path, key):
    """The name comes from the request."""
    folder = tmp_path / "posters"
    folder.mkdir()

    def handler(req):
        return httpx.Response(200, content=b"img")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            t = TmdbClient("k", tmp_path / "t.db", poster_dir=folder, client=c)
            ok = await t.get_image("/a.jpg", "7-s1e2")
            return ok, await t.get_image("/a.jpg", key)

    ok, bad = asyncio.run(go())
    assert ok == folder / "7-s1e2-w300.jpg" and ok.exists() and bad is None
    assert [p.name for p in tmp_path.rglob("*.jpg")] == ["7-s1e2-w300.jpg"]
