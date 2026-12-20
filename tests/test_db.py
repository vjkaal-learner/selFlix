from app.db import run_migrations


def test_initial_migration_creates_catalog_schema(tmp_path):
    database = tmp_path / "media.db"

    applied = run_migrations(database)

    assert applied == [1, 2]

    from app.db import connect

    with connect(database) as connection:
        tables = {
            row["name"]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        versions = connection.execute("SELECT version FROM schema_migrations").fetchall()

    assert "libraries" in tables
    assert "media_items" in tables
    assert "episodes" in tables
    assert "subtitle_tracks" in tables
    assert "playback_state" in tables
    assert "scan_jobs" in tables
    assert "media_metadata" in tables
    assert "subtitles" in tables
    assert "enrichment_jobs" in tables
    assert [row["version"] for row in versions] == [1, 2]

    assert run_migrations(database) == []
