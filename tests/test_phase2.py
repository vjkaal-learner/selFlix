from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.db import connect, run_migrations
from app.enrichment import enrich_media
from app.parser import parse_episode, parse_movie
from app.scanner import add_library, scan_library


def test_filename_parser_episode_fixtures():
    direct = parse_episode("Series.Name.S01E03.1080p.mkv")
    assert direct is not None
    assert direct.series_title == "Series Name"
    assert direct.season_number == 1
    assert direct.episode_number == 3

    folder = parse_episode("Series Name/Season 1/episode 4.mkv")
    assert folder is not None
    assert folder.series_title == "Series Name"
    assert folder.season_number == 1
    assert folder.episode_number == 4

    numeric = parse_episode("Series Name/Season 2/12.mkv")
    assert numeric is not None
    assert numeric.series_title == "Series Name"
    assert numeric.season_number == 2
    assert numeric.episode_number == 12


def test_filename_parser_movie_fixture():
    movie = parse_movie("Movie Name (2024).mkv")
    assert movie.title == "Movie Name"
    assert movie.year == 2024


def test_scan_groups_episode_and_creates_enrichment_job(tmp_path):
    database = tmp_path / "media.db"
    root = tmp_path / "media"
    (root / "Series Name" / "Season 1").mkdir(parents=True)
    (root / "Series Name" / "Season 1" / "episode 4.mkv").write_bytes(b"episode")
    run_migrations(database)

    library_id = add_library(database, "TV", str(root))
    scan_library(database, library_id)

    with connect(database) as connection:
        episode = connection.execute(
            "SELECT e.season_number, e.episode_number, s.title "
            "FROM episodes e JOIN series s ON s.id = e.series_id"
        ).fetchone()
        job = connection.execute("SELECT status FROM enrichment_jobs").fetchone()

    assert episode is not None
    assert episode["title"] == "Series Name"
    assert episode["season_number"] == 1
    assert episode["episode_number"] == 4
    assert job["status"] == "queued"


def test_external_subtitle_is_indexed(tmp_path, monkeypatch):
    database = tmp_path / "media.db"
    root = tmp_path / "media"
    root.mkdir()
    media = root / "Movie.mkv"
    media.write_bytes(b"media")
    (root / "Movie.en.srt").write_text("subtitle", encoding="utf-8")
    run_migrations(database)

    library_id = add_library(database, "Movies", str(root))
    scan_library(database, library_id)
    with connect(database) as connection:
        media_item_id = connection.execute("SELECT id FROM media_items").fetchone()["id"]

    def missing_ffprobe(_path):
        raise RuntimeError("ffprobe unavailable")

    monkeypatch.setattr("app.enrichment.probe_media", missing_ffprobe)
    result = enrich_media(database, media_item_id)

    assert result["status"] == "failed"
    with connect(database) as connection:
        subtitle = connection.execute(
            "SELECT source_type, relative_path, language FROM subtitles"
        ).fetchone()
    assert subtitle is not None
    assert subtitle["source_type"] == "external"
    assert subtitle["language"] == "en"


@pytest.fixture
def phase2_api(tmp_path, monkeypatch):
    database = tmp_path / "media.db"
    root = tmp_path / "media"
    (root / "Series Name" / "Season 1").mkdir(parents=True)
    episode = root / "Series Name" / "Season 1" / "episode 4.mp4"
    episode.write_bytes(b"0123456789")
    run_migrations(database)

    library_id = add_library(database, "TV", str(root))
    scan_library(database, library_id)
    monkeypatch.setattr(main_module, "DATABASE_PATH", database)

    with TestClient(main_module.app) as client:
        yield client, database, library_id


def test_group_browse_and_progress_apis(phase2_api):
    client, database, library_id = phase2_api

    browse = client.get(f"/api/libraries/{library_id}/browse")
    assert browse.status_code == 200
    assert browse.json()["series"][0]["title"] == "Series Name"

    series = client.get("/api/series", params={"library_id": library_id})
    assert series.status_code == 200
    series_id = series.json()[0]["id"]

    seasons = client.get(f"/api/series/{series_id}/seasons")
    assert seasons.status_code == 200
    assert seasons.json()[0]["season_number"] == 1

    episodes = client.get(f"/api/series/{series_id}/episodes", params={"season_number": 1})
    assert episodes.status_code == 200
    media_id = episodes.json()[0]["id"]

    progress = client.put(
        f"/api/media/{media_id}/progress",
        json={"position_seconds": 42, "completed": True},
    )
    assert progress.status_code == 200
    assert progress.json()["position_seconds"] == 42
    assert progress.json()["completed"] == 1

    detail = client.get(f"/api/media/{media_id}")
    assert detail.status_code == 200
    assert detail.json()["playback"]["position_seconds"] == 42
