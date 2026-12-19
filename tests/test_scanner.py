import os
from datetime import datetime, timedelta, timezone

from app.db import connect, run_migrations
from app.scanner import add_library, scan_library


def test_incremental_scan_is_idempotent_and_marks_missing(tmp_path):
    database = tmp_path / "media.db"
    root = tmp_path / "Movies"
    (root / "TV Show").mkdir(parents=True)
    run_migrations(database)

    movie = root / "The.Movie.2024.mkv"
    episode = root / "TV Show" / "Show.S01E03.mkv"
    movie.write_bytes(b"movie")
    episode.write_bytes(b"episode")

    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"outside")
    os.symlink(outside, root / "escaped.mp4")

    library_id = add_library(database, "Movies", str(root))

    first = scan_library(database, library_id)
    assert first["added"] == 2
    assert first["discovered"] == 2

    second = scan_library(database, library_id)
    assert second["added"] == 0
    assert second["updated"] == 0
    assert second["missing"] == 0

    movie.write_bytes(b"changed movie content")
    changed = scan_library(database, library_id)
    assert changed["updated"] >= 1

    episode.unlink()
    missing = scan_library(database, library_id)
    assert missing["missing"] == 1

    with connect(database) as connection:
        rows = connection.execute(
            "SELECT relative_path, media_type, missing FROM media_items ORDER BY relative_path"
        ).fetchall()

    assert [(row["relative_path"], row["media_type"], row["missing"]) for row in rows] == [
        ("TV Show/Show.S01E03.mkv", "episode", 1),
        ("The.Movie.2024.mkv", "movie", 0),
    ]


def test_hidden_temporary_and_sample_files_are_ignored(tmp_path):
    database = tmp_path / "media.db"
    root = tmp_path / "library"
    root.mkdir()
    run_migrations(database)

    (root / ".hidden.mp4").write_bytes(b"hidden")
    (root / "download.part").write_bytes(b"partial")
    (root / "sample.movie.mp4").write_bytes(b"sample")
    (root / "real.mp4").write_bytes(b"real")

    library_id = add_library(database, "Library", str(root))
    result = scan_library(database, library_id)

    assert result["discovered"] == 1


def test_confirmed_missing_item_is_removed_after_retention(tmp_path):
    database = tmp_path / "media.db"
    root = tmp_path / "library"
    root.mkdir()
    run_migrations(database)

    media = root / "Old.Movie.mp4"
    media.write_bytes(b"old")

    library_id = add_library(database, "Library", str(root))
    scan_library(database, library_id)

    media.unlink()
    scan_library(database, library_id)

    old = (datetime.now(timezone.utc) - timedelta(days=31)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    with connect(database) as connection:
        connection.execute("UPDATE media_items SET updated_at = ? WHERE library_id = ?", (old, library_id))
        connection.commit()

    result = scan_library(database, library_id)

    assert result["removed"] == 1
    with connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) AS count FROM media_items").fetchone()["count"] == 0
