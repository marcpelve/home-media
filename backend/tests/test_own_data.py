"""The tests must not use the checkout's own data (conftest._own_data)."""
from pathlib import Path

from fastapi.testclient import TestClient

import app.main as main
from app.drive_auth import make_cloud_backend

BACKEND = Path(main.__file__).resolve().parents[1]


def test_the_app_starts_on_an_empty_folder_of_its_own(tmp_path):
    repo = BACKEND.parent
    with TestClient(main.app) as client:
        paths = [main.app.state.db_path, main.app.state.download_dir, main.app.state.poster_dir]
        assert client.get("/watch").json()["items"] == []
        assert not main.app.state.tmdb_client.is_configured()
        assert not main.app.state.torbox_client.is_configured()
        # Without Drive the background sync has nowhere to read or write.
        assert make_cloud_backend(main.app.state.db_path) is None
    for p in paths:
        assert repo not in Path(p).resolve().parents, p
