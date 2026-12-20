import asyncio
import json
import mimetypes
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from app.config import DATABASE_PATH, SCAN_INTERVAL_HOURS, STALE_SCAN_HOURS, SUPPORTED_EXTENSIONS
from app.db import connect, run_migrations
from app.scanner import scan_all, scan_library, seed_libraries
from app.enrichment import process_enrichment_queue


CHUNK_SIZE = 1024 * 1024


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@asynccontextmanager
async def lifespan(app: FastAPI):
    run_migrations(DATABASE_PATH)

    seed_json = os.getenv("MEDIA_LIBRARIES")
    if seed_json:
        try:
            libraries = json.loads(seed_json)
            if not isinstance(libraries, list):
                raise ValueError("MEDIA_LIBRARIES must be a JSON array")
            seed_libraries(DATABASE_PATH, libraries)
        except Exception as error:
            app.state.startup_error = str(error)

    now = datetime.now(timezone.utc)
    with connect(DATABASE_PATH) as connection:
        libraries = connection.execute(
            "SELECT id, last_scan_at FROM libraries WHERE enabled = 1"
        ).fetchall()

    for library in libraries:
        last_scan = library["last_scan_at"]
        stale = True
        if last_scan:
            try:
                parsed = datetime.fromisoformat(last_scan.replace("Z", "+00:00"))
                stale = (now - parsed).total_seconds() >= STALE_SCAN_HOURS * 3600
            except ValueError:
                stale = True
        if stale:
            try:
                await asyncio.to_thread(scan_library, DATABASE_PATH, int(library["id"]))
            except Exception:
                continue

    try:
        await asyncio.to_thread(process_enrichment_queue, DATABASE_PATH, 20)
    except Exception:
        pass

    async def scheduler() -> None:
        while True:
            await asyncio.sleep(30)
            try:
                await asyncio.to_thread(process_enrichment_queue, DATABASE_PATH, 20)
            except Exception:
                pass

            if SCAN_INTERVAL_HOURS > 0:
                # Scheduled catalog scans are handled separately in an interval cycle.
                pass

    async def scan_scheduler() -> None:
        if SCAN_INTERVAL_HOURS <= 0:
            return
        while True:
            await asyncio.sleep(SCAN_INTERVAL_HOURS * 3600)
            try:
                await asyncio.to_thread(scan_all, DATABASE_PATH)
            except Exception:
                continue

    task = asyncio.create_task(scheduler())
    scan_task = asyncio.create_task(scan_scheduler())
    try:
        yield
    finally:
        task.cancel()
        scan_task.cancel()
        for background_task in (task, scan_task):
            try:
                await background_task
            except asyncio.CancelledError:
                pass


app = FastAPI(title="Media Library", lifespan=lifespan)


class PlaybackProgress(BaseModel):
    position_seconds: int = Field(default=0, ge=0)
    completed: bool = False


def get_db():
    with connect(DATABASE_PATH) as connection:
        yield connection


@app.get("/health")
def health():
    startup_error = getattr(app.state, "startup_error", None)
    result = {"status": "ok" if startup_error is None else "degraded"}
    if startup_error:
        result["startup_error"] = startup_error
    return result


@app.get("/api/libraries")
def list_libraries(db=Depends(get_db)):
    rows = db.execute(
        "SELECT id, name, root_path, enabled, last_scan_at, last_scan_status, last_scan_message FROM libraries ORDER BY id"
    ).fetchall()
    return [dict(row) for row in rows]


@app.post("/api/libraries/{library_id}/rescan")
async def rescan_library(library_id: int):
    try:
        result = await asyncio.to_thread(scan_library, DATABASE_PATH, library_id)
    except Exception as error:
        raise HTTPException(status_code=409, detail=str(error))
    return result


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@app.get("/api/media")
def list_media(
    q: str | None = None,
    library_id: int | None = None,
    media_type: str | None = None,
    include_missing: bool = False,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db=Depends(get_db),
):
    where = ["1 = 1"]
    params: list[object] = []

    if not include_missing:
        where.append("mi.missing = 0")
    if library_id is not None:
        where.append("mi.library_id = ?")
        params.append(library_id)
    if media_type in {"movie", "episode"}:
        where.append("mi.media_type = ?")
        params.append(media_type)
    if q:
        term = escape_like(q.strip())
        where.append("(mi.display_name LIKE ? ESCAPE '\\' OR mi.relative_path LIKE ? ESCAPE '\\')")
        params.extend([f"%{term}%", f"%{term}%"])

    params.extend([limit, offset])
    rows = db.execute(
        "SELECT mi.id, mi.library_id, mi.relative_path, mi.display_name, mi.media_type, "
        "mi.extension, mi.size_bytes, mi.modified_at, mi.missing, mi.created_at, mi.updated_at "
        "FROM media_items mi "
        "WHERE " + " AND ".join(where) +
        " ORDER BY mi.display_name COLLATE NOCASE, mi.relative_path COLLATE NOCASE LIMIT ? OFFSET ?",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/media/{media_id}")
def get_media(media_id: int, db=Depends(get_db)):
    row = db.execute(
        "SELECT mi.*, l.name AS library_name, l.enabled AS library_enabled "
        "FROM media_items mi JOIN libraries l ON l.id = mi.library_id WHERE mi.id = ?",
        (media_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Media item not found")

    result = dict(row)
    result["metadata"] = dict(db.execute(
        "SELECT * FROM media_metadata WHERE media_item_id = ?", (media_id,)
    ).fetchone() or {})
    result["subtitles"] = [dict(subtitle) for subtitle in db.execute(
        "SELECT id, source_type, relative_path, language, title, track_index "
        "FROM subtitles WHERE media_item_id = ? ORDER BY source_type, track_index, relative_path",
        (media_id,),
    ).fetchall()]
    result["playback"] = dict(db.execute(
        "SELECT position_seconds, completed, updated_at FROM playback_state WHERE media_item_id = ?",
        (media_id,),
    ).fetchone() or {"position_seconds": 0, "completed": 0, "updated_at": None})
    return result


@app.get("/api/movies")
def list_movies(library_id: int | None = None, include_missing: bool = False, db=Depends(get_db)):
    where = ["mi.media_type = 'movie'"]
    params: list[object] = []
    if not include_missing:
        where.append("mi.missing = 0")
    if library_id is not None:
        where.append("mi.library_id = ?")
        params.append(library_id)
    rows = db.execute(
        "SELECT mi.*, l.name AS library_name FROM media_items mi "
        "JOIN libraries l ON l.id = mi.library_id WHERE " + " AND ".join(where) +
        " ORDER BY mi.display_name COLLATE NOCASE",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/series")
def list_series(library_id: int | None = None, db=Depends(get_db)):
    where = ["1 = 1"]
    params: list[object] = []
    if library_id is not None:
        where.append("s.library_id = ?")
        params.append(library_id)
    rows = db.execute(
        "SELECT s.id, s.library_id, s.title, s.sort_title, s.year, "
        "COUNT(CASE WHEN mi.id IS NOT NULL THEN 1 END) AS episode_count "
        "FROM series s LEFT JOIN episodes e ON e.series_id = s.id "
        "LEFT JOIN media_items mi ON mi.id = e.media_item_id AND mi.missing = 0 "
        "WHERE " + " AND ".join(where) +
        " GROUP BY s.id, s.library_id, s.title, s.sort_title, s.year "
        "ORDER BY s.sort_title COLLATE NOCASE, s.title COLLATE NOCASE",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/series/{series_id}/seasons")
def list_seasons(series_id: int, db=Depends(get_db)):
    if db.execute("SELECT 1 FROM series WHERE id = ?", (series_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail="Series not found")
    rows = db.execute(
        "SELECT e.season_number, COUNT(*) AS episode_count "
        "FROM episodes e JOIN media_items mi ON mi.id = e.media_item_id "
        "WHERE e.series_id = ? AND mi.missing = 0 "
        "GROUP BY e.season_number ORDER BY e.season_number IS NULL, e.season_number",
        (series_id,),
    ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/series/{series_id}/episodes")
def list_episodes(series_id: int, season_number: int | None = None, db=Depends(get_db)):
    if db.execute("SELECT 1 FROM series WHERE id = ?", (series_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail="Series not found")
    where = ["e.series_id = ?", "mi.missing = 0"]
    params: list[object] = [series_id]
    if season_number is not None:
        where.append("e.season_number = ?")
        params.append(season_number)
    rows = db.execute(
        "SELECT mi.id, mi.relative_path, mi.display_name, mi.extension, mi.size_bytes, "
        "e.season_number, e.episode_number, e.sort_name "
        "FROM episodes e JOIN media_items mi ON mi.id = e.media_item_id "
        "WHERE " + " AND ".join(where) +
        " ORDER BY e.season_number IS NULL, e.season_number, e.episode_number IS NULL, e.episode_number, mi.relative_path",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/libraries/{library_id}/browse")
def browse_library(library_id: int, db=Depends(get_db)):
    if db.execute("SELECT 1 FROM libraries WHERE id = ?", (library_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail="Library not found")
    movies = db.execute(
        "SELECT id, relative_path, display_name, size_bytes, duration_seconds, width, height "
        "FROM media_items WHERE library_id = ? AND media_type = 'movie' AND missing = 0 "
        "ORDER BY display_name COLLATE NOCASE",
        (library_id,),
    ).fetchall()
    series = db.execute(
        "SELECT s.id, s.title, s.sort_title, s.year, COUNT(CASE WHEN mi.id IS NOT NULL THEN 1 END) AS episode_count "
        "FROM series s LEFT JOIN episodes e ON e.series_id = s.id "
        "LEFT JOIN media_items mi ON mi.id = e.media_item_id AND mi.missing = 0 "
        "WHERE s.library_id = ? GROUP BY s.id ORDER BY s.sort_title COLLATE NOCASE, s.title COLLATE NOCASE",
        (library_id,),
    ).fetchall()
    return {"movies": [dict(row) for row in movies], "series": [dict(row) for row in series]}


@app.put("/api/media/{media_id}/progress")
def update_progress(media_id: int, payload: PlaybackProgress, db=Depends(get_db)):
    if db.execute("SELECT 1 FROM media_items WHERE id = ?", (media_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail="Media item not found")
    now = utc_now()
    db.execute(
        "INSERT INTO playback_state (media_item_id, position_seconds, completed, updated_at) "
        "VALUES (?, ?, ?, ?) "
        "ON CONFLICT(media_item_id) DO UPDATE SET position_seconds = excluded.position_seconds, "
        "completed = excluded.completed, updated_at = excluded.updated_at",
        (media_id, payload.position_seconds, 1 if payload.completed else 0, now),
    )
    db.commit()
    row = db.execute(
        "SELECT media_item_id, position_seconds, completed, updated_at FROM playback_state WHERE media_item_id = ?",
        (media_id,),
    ).fetchone()
    return dict(row)


@app.post("/api/enrichment/process")
def process_enrichment(limit: int = Query(default=20, ge=1, le=100)):
    return process_enrichment_queue(DATABASE_PATH, limit)


def resolve_media_path(db, media_id: int) -> tuple[dict, Path]:
    row = db.execute(
        "SELECT mi.id, mi.relative_path, mi.extension, mi.missing, "
        "l.root_path, l.enabled AS library_enabled "
        "FROM media_items mi JOIN libraries l ON l.id = mi.library_id WHERE mi.id = ?",
        (media_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Media item not found")
    if not int(row["library_enabled"]):
        raise HTTPException(status_code=409, detail="Library is disabled")
    if int(row["missing"]):
        raise HTTPException(status_code=410, detail="Media item is missing")

    relative = Path(row["relative_path"])
    if relative.is_absolute():
        raise HTTPException(status_code=400, detail="Invalid catalog path")

    try:
        root = Path(row["root_path"]).resolve(strict=True)
        candidate = (root / relative).resolve(strict=True)
        candidate.relative_to(root)
    except (FileNotFoundError, RuntimeError, OSError, ValueError):
        raise HTTPException(status_code=410, detail="Media file is unavailable")

    if not candidate.is_file():
        raise HTTPException(status_code=410, detail="Media file is unavailable")
    if candidate.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=415, detail="Unsupported media format")

    return dict(row), candidate


def parse_range(range_header: str | None, size: int) -> tuple[int, int] | None:
    if not range_header:
        return None
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
    if not match:
        return (-1, -1)

    start_text, end_text = match.groups()
    if start_text:
        start = int(start_text)
        end = int(end_text) if end_text else size - 1
        if end >= size:
            end = size - 1
        if start > end or start >= size:
            return (-1, -1)
        return start, end

    if end_text:
        suffix = int(end_text)
        if suffix <= 0:
            return (-1, -1)
        start = max(size - suffix, 0)
        return start, size - 1

    return (-1, -1)


def file_stream(path: Path, start: int = 0, end: int | None = None):
    with path.open("rb") as file:
        file.seek(start)
        remaining = (end - start + 1) if end is not None else None
        while True:
            read_size = CHUNK_SIZE if remaining is None else min(CHUNK_SIZE, remaining)
            if read_size <= 0:
                break
            chunk = file.read(read_size)
            if not chunk:
                break
            yield chunk
            if remaining is not None:
                remaining -= len(chunk)


@app.api_route("/api/media/{media_id}/stream", methods=["GET", "HEAD"])
def stream_media(media_id: int, request: Request, db=Depends(get_db)):
    row, path = resolve_media_path(db, media_id)
    size = path.stat().st_size
    content_type = mimetypes.types_map.get(path.suffix.lower())
    if path.suffix.lower() == ".mkv":
        content_type = "video/x-matroska"
    elif path.suffix.lower() == ".mp4":
        content_type = "video/mp4"

    base_headers = {
        "Accept-Ranges": "bytes",
        "Content-Type": content_type or "application/octet-stream",
        "Content-Length": str(size),
    }

    if request.method == "HEAD":
        return Response(status_code=200, headers=base_headers)

    parsed = parse_range(request.headers.get("Range"), size)
    if parsed == (-1, -1):
        return Response(
            status_code=416,
            headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"},
        )

    if parsed is None:
        return StreamingResponse(file_stream(path), status_code=200, headers=base_headers, media_type=base_headers["Content-Type"])

    start, end = parsed
    headers = {
        **base_headers,
        "Content-Length": str(end - start + 1),
        "Content-Range": f"bytes {start}-{end}/{size}",
    }
    return StreamingResponse(
        file_stream(path, start, end),
        status_code=206,
        headers=headers,
        media_type=base_headers["Content-Type"],
    )
