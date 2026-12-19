from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.db import connect, run_migrations
from app.scanner import add_library, scan_library


@pytest.fixture
def media_api(tmp_path, monkeypatch):
    database = tmp_path / "media.db"
    root = tmp_path / "media"
    root.mkdir()
    run_migrations(database)

    library_id = add_library(database, "Movies", str(root))
    file_path = root / "Example.Movie.mp4"
    file_path.write_bytes(b"0123456789abcdef")
    scan_library(database, library_id)

    monkeypatch.setattr(main_module, "DATABASE_PATH", database)

    with TestClient(main_module.app) as client:
        yield client, database, library_id, file_path


def test_search_and_library_api(media_api):
    client, _, library_id, _ = media_api

    libraries = client.get("/api/libraries")
    assert libraries.status_code == 200
    assert libraries.json()[0]["id"] == library_id

    found = client.get("/api/media", params={"q": "Example"})
    assert found.status_code == 200
    assert len(found.json()) == 1
    assert found.json()[0]["display_name"] == "Example Movie"


def test_rescan_endpoint(media_api):
    client, _, library_id, _ = media_api

    response = client.post(f"/api/libraries/{library_id}/rescan")

    assert response.status_code == 200
    assert response.json()["discovered"] == 1


def test_byte_range_streaming(media_api):
    client, _, _, file_path = media_api

    media = client.get("/api/media", params={"q": "Example"}).json()[0]

    full = client.get(f"/api/media/{media['id']}/stream")
    assert full.status_code == 200
    assert full.content == file_path.read_bytes()

    ranged = client.get(
        f"/api/media/{media['id']}/stream",
        headers={"Range": "bytes=2-5"},
    )
    assert ranged.status_code == 206
    assert ranged.content == b"2345"
    assert ranged.headers["Content-Range"] == "bytes 2-5/16"

    head = client.head(f"/api/media/{media['id']}/stream")
    assert head.status_code == 200
    assert head.headers["Accept-Ranges"] == "bytes"


def test_catalog_path_cannot_escape_library(media_api):
    client, database, _, _ = media_api

    media = client.get("/api/media").json()[0]
    with connect(database) as connection:
        connection.execute(
            "UPDATE media_items SET relative_path = '../../secret.mp4' WHERE id = ?",
            (media["id"],),
        )
        connection.commit()

    response = client.get(f"/api/media/{media['id']}/stream")

    assert response.status_code in {400, 410}
