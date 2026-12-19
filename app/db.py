import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.config import DATABASE_PATH


MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def connect(database_path: Path | str = DATABASE_PATH) -> sqlite3.Connection:
    path = Path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


@contextmanager
def database(database_path: Path | str = DATABASE_PATH) -> Iterator[sqlite3.Connection]:
    connection = connect(database_path)
    try:
        yield connection
    finally:
        connection.close()


def run_migrations(database_path: Path | str = DATABASE_PATH) -> list[int]:
    with database(database_path) as connection:
        table_exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()
        applied = (
            {row["version"] for row in connection.execute("SELECT version FROM schema_migrations")}
            if table_exists
            else set()
        )
        newly_applied: list[int] = []

        for migration in sorted(MIGRATIONS_DIR.glob("*.sql")):
            stem = migration.stem
            version_text = stem.split("_", 1)[0]
            if not version_text.isdigit():
                continue
            version = int(version_text)
            if version in applied:
                continue

            connection.executescript("BEGIN;\n" + migration.read_text(encoding="utf-8") + "\nCOMMIT;\n")
            connection.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))",
                (version,),
            )
            connection.commit()
            newly_applied.append(version)

        return newly_applied
