import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from app.config import STALE_RETENTION_DAYS, SUPPORTED_EXTENSIONS
from app.db import connect
from app.grouping import sync_media_grouping
from app.parser import parse_episode


_SCAN_LOCK = threading.RLock()
_EPISODE_PATTERN = re.compile(
    r"(?:s\s*([0-9]{1,2})\s*e\s*([0-9]{1,3})|([0-9]{1,2})x([0-9]{1,3})|season\s*([0-9]{1,2}).*episode\s*([0-9]{1,3}))",
    re.IGNORECASE,
)


class ScanError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def is_hidden_or_temp(path: Path) -> bool:
    name = path.name.lower()
    if name.startswith("."):
        return True
    if name.endswith((".tmp", ".part", ".crdownload", ".!ut")):
        return True
    if re.search(r"(^|[. _-])sample([. _-]|$)", name):
        return True
    return False


def classify_media(relative_path: str, extension: str) -> tuple[str, str]:
    path = Path(relative_path)
    stem = path.stem
    display_name = re.sub(r"[._]+", " ", stem).strip()
    if not display_name:
        display_name = stem

    if parse_episode(relative_path) is not None:
        media_type = "episode"
    else:
        media_type = "movie"

    return media_type, display_name or path.name


def validate_library_root(root_path: str) -> tuple[Path, Path]:
    root = Path(root_path).expanduser()
    if not root.is_absolute():
        root = root.resolve()

    try:
        resolved = root.resolve(strict=True)
    except (FileNotFoundError, RuntimeError, OSError) as error:
        raise ScanError(f"Library root is missing or invalid: {root}") from error

    if not resolved.is_dir():
        raise ScanError(f"Library root is not a directory: {root}")

    return root.absolute(), resolved


def walk_media_files(root_path: str) -> tuple[list[dict], list[str]]:
    root, resolved_root = validate_library_root(root_path)
    discovered: list[dict] = []
    errors: list[str] = []
    visited_directories: set[Path] = set()

    def record_file(file_path: Path) -> None:
        if is_hidden_or_temp(file_path):
            return

        extension = file_path.suffix.lower()
        if extension not in SUPPORTED_EXTENSIONS:
            return

        try:
            resolved_file = file_path.resolve(strict=True)
            resolved_file.relative_to(resolved_root)
        except (FileNotFoundError, RuntimeError, OSError, ValueError):
            return

        if not resolved_file.is_file():
            return

        try:
            relative_path = file_path.absolute().relative_to(root).as_posix()
            stat = resolved_file.stat()
        except (OSError, ValueError) as error:
            errors.append(f"{file_path}: {error}")
            return

        media_type, display_name = classify_media(relative_path, extension)
        discovered.append(
            {
                "relative_path": relative_path,
                "display_name": display_name,
                "media_type": media_type,
                "extension": extension,
                "size_bytes": stat.st_size,
                "modified_at": int(stat.st_mtime),
            }
        )

    def walk_directory(directory: Path) -> None:
        try:
            resolved_directory = directory.resolve(strict=True)
            resolved_directory.relative_to(resolved_root)
        except (FileNotFoundError, RuntimeError, OSError, ValueError):
            return

        if resolved_directory in visited_directories:
            return
        visited_directories.add(resolved_directory)

        try:
            entries = list(os.scandir(directory))
        except OSError as error:
            errors.append(f"{directory}: {error.strerror or str(error)}")
            return

        for entry in entries:
            entry_path = Path(entry.path)
            if is_hidden_or_temp(entry_path):
                continue

            try:
                if entry.is_dir(follow_symlinks=True):
                    walk_directory(entry_path)
                elif entry.is_file(follow_symlinks=True):
                    record_file(entry_path)
            except OSError as error:
                errors.append(f"{entry_path}: {error.strerror or str(error)}")

    walk_directory(root)
    return discovered, errors


def add_library(database_path, name: str, root_path: str) -> int:
    _, resolved = validate_library_root(root_path)
    with connect(database_path) as connection:
        connection.execute(
            "INSERT INTO libraries (name, root_path, enabled) VALUES (?, ?, 1)",
            (name, str(resolved)),
        )
        connection.commit()
        row = connection.execute("SELECT last_insert_rowid() AS id").fetchone()
        return int(row["id"])


def seed_libraries(database_path, libraries: Iterable[dict]) -> None:
    with connect(database_path) as connection:
        for library in libraries:
            name = str(library["name"])
            root_path = str(library["root_path"])
            _, resolved = validate_library_root(root_path)
            connection.execute(
                "INSERT OR IGNORE INTO libraries (name, root_path, enabled) VALUES (?, ?, 1)",
                (name, str(resolved)),
            )
        connection.commit()


def _create_running_job(connection: sqlite3.Connection) -> int:
    started_at = utc_now()
    cursor = connection.execute(
        "INSERT INTO scan_jobs (started_at, status) VALUES (?, 'running')",
        (started_at,),
    )
    connection.commit()
    return int(cursor.lastrowid)


def _fail_job(connection: sqlite3.Connection, job_id: int, library_id: int, message: str) -> None:
    now = utc_now()
    connection.execute(
        "UPDATE scan_jobs SET finished_at = ?, status = 'failed', errors = 1 WHERE id = ?",
        (now, job_id),
    )
    connection.execute(
        "UPDATE libraries SET last_scan_at = ?, last_scan_status = 'failed', last_scan_message = ? WHERE id = ?",
        (now, message[:2000], library_id),
    )
    connection.commit()


def scan_library(database_path, library_id: int) -> dict:
    with _SCAN_LOCK:
        with connect(database_path) as connection:
            library = connection.execute(
                "SELECT id, name, root_path, enabled FROM libraries WHERE id = ?",
                (library_id,),
            ).fetchone()
            if library is None:
                raise ScanError("Library not found")
            if not int(library["enabled"]):
                raise ScanError("Library is disabled")
            job_id = _create_running_job(connection)

        try:
            discovered, errors = walk_media_files(str(library["root_path"]))
            if errors:
                raise ScanError("Scan encountered filesystem errors: " + "; ".join(errors[:10]))

            now = utc_now()
            with connect(database_path) as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT COALESCE(MAX(scan_generation), 0) AS generation FROM media_items WHERE library_id = ?",
                    (library_id,),
                ).fetchone()
                generation = int(row["generation"] or 0) + 1

                added = 0
                updated = 0
                seen_paths: set[str] = set()

                for item in discovered:
                    relative_path = item["relative_path"]
                    seen_paths.add(relative_path)
                    existing = connection.execute(
                        "SELECT * FROM media_items WHERE library_id = ? AND relative_path = ?",
                        (library_id, relative_path),
                    ).fetchone()

                    if existing is None:
                        cursor = connection.execute(
                            "INSERT INTO media_items "
                            "(library_id, relative_path, display_name, media_type, extension, size_bytes, modified_at, missing, scan_generation, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                            (
                                library_id,
                                relative_path,
                                item["display_name"],
                                item["media_type"],
                                item["extension"],
                                item["size_bytes"],
                                item["modified_at"],
                                generation,
                                now,
                                now,
                            ),
                        )
                        media_item_id = int(cursor.lastrowid)
                        sync_media_grouping(connection, library_id, media_item_id, relative_path, item["media_type"])
                        connection.execute(
                            "INSERT OR IGNORE INTO enrichment_jobs (media_item_id, status, queued_at) VALUES (?, 'queued', ?)",
                            (media_item_id, now),
                        )
                        added += 1
                        continue

                    changed = (
                        existing["display_name"] != item["display_name"]
                        or existing["media_type"] != item["media_type"]
                        or existing["extension"] != item["extension"]
                        or existing["size_bytes"] != item["size_bytes"]
                        or existing["modified_at"] != item["modified_at"]
                        or int(existing["missing"]) == 1
                    )

                    if changed:
                        connection.execute(
                            "UPDATE media_items SET display_name = ?, media_type = ?, extension = ?, size_bytes = ?, modified_at = ?, missing = 0, scan_generation = ?, updated_at = ? "
                            "WHERE id = ?",
                            (
                                item["display_name"],
                                item["media_type"],
                                item["extension"],
                                item["size_bytes"],
                                item["modified_at"],
                                generation,
                                now,
                                int(existing["id"]),
                            ),
                        )
                        updated += 1
                        sync_media_grouping(connection, library_id, int(existing["id"]), relative_path, item["media_type"])
                        connection.execute(
                            "INSERT OR IGNORE INTO enrichment_jobs (media_item_id, status, queued_at) VALUES (?, 'queued', ?)",
                            (int(existing["id"]), now),
                        )
                        connection.execute(
                            "UPDATE enrichment_jobs SET status = 'queued', queued_at = ?, error = NULL WHERE media_item_id = ?",
                            (now, int(existing["id"])),
                        )
                    else:
                        connection.execute(
                            "UPDATE media_items SET scan_generation = ? WHERE id = ?",
                            (generation, int(existing["id"])),
                        )
                        sync_media_grouping(connection, library_id, int(existing["id"]), relative_path, item["media_type"])

                mismatch = connection.execute(
                    "SELECT id, missing FROM media_items WHERE library_id = ? AND scan_generation != ?",
                    (library_id, generation),
                ).fetchall()
                newly_missing = 0
                for item in mismatch:
                    if int(item["missing"] == 0):
                        newly_missing += 1
                    connection.execute(
                        "UPDATE media_items SET missing = 1, scan_generation = ?, updated_at = CASE WHEN missing = 0 THEN ? ELSE updated_at END WHERE id = ?",
                        (generation, now, int(item["id"])),
                    )

                cutoff = (datetime.now(timezone.utc) - timedelta(days=STALE_RETENTION_DAYS)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
                stale_cursor = connection.execute(
                    "DELETE FROM media_items WHERE library_id = ? AND missing = 1 AND updated_at < ?",
                    (library_id, cutoff),
                )
                removed = int(stale_cursor.rowcount)

                message = f"Discovered {len(discovered)} files; added {added}; updated {updated}; removed {removed} stale entries"
                connection.execute(
                    "UPDATE libraries SET last_scan_at = ?, last_scan_status = 'success', last_scan_message = ? WHERE id = ?",
                    (now, message, library_id),
                )
                connection.execute(
                    "UPDATE scan_jobs SET finished_at = ?, status = 'success', discovered = ?, added = ?, updated = ?, missing = ?, errors = 0 WHERE id = ?",
                    (now, len(discovered), added, updated, len(mismatch), job_id),
                )
                connection.commit()

            return {
                "library_id": library_id,
                "job_id": job_id,
                "discovered": len(discovered),
                "added": added,
                "updated": updated,
                "missing": len(mismatch),
                "removed": removed,
            }

        except Exception as error:
            message = str(error) or error.__class__.__name__
            with connect(database_path) as connection:
                _fail_job(connection, job_id, library_id, message)
            raise


def scan_all(database_path) -> list[dict]:
    with connect(database_path) as connection:
        libraries = connection.execute(
            "SELECT id FROM libraries WHERE enabled = 1 ORDER BY id"
        ).fetchall()
    return [scan_library(database_path, int(library["id"])) for library in libraries]
