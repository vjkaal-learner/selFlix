import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from app.db import connect


SUBTITLE_EXTENSIONS = {".srt", ".vtt", ".ass", ".sub", ".idx"}
_LANGUAGE_HINTS = {
    "eng": "en", "english": "en", "en": "en",
    "hin": "hi", "hindi": "hi", "hi": "hi",
    "jpn": "ja", "japanese": "ja", "ja": "ja",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def infer_language(filename: str) -> tuple[str | None, str]:
    stem = Path(filename).stem.lower()
    title = Path(filename).stem
    for hint, code in _LANGUAGE_HINTS.items():
        if hint in stem.replace(".", " ").replace("_", " ").replace("-", " ").split():
            return code, title
    return None, title


def ffprobe_available() -> str | None:
    return shutil.which("ffprobe")


def probe_media(path: Path, timeout: float = 30.0) -> dict:
    executable = ffprobe_available()
    if executable is None:
        raise RuntimeError("ffprobe is not installed")

    command = [
        executable,
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or "ffprobe failed").strip()[:2000])

    data = json.loads(result.stdout or "{}")
    streams = data.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio_codecs = [stream.get("codec_name") for stream in streams if stream.get("codec_type") == "audio" and stream.get("codec_name")]

    duration = None
    if data.get("format", {}).get("duration"):
        try:
            duration = float(data["format"]["duration"])
        except (TypeError, ValueError):
            pass
    if duration is None:
        durations = [stream.get("duration") for stream in streams if stream.get("duration")]
        if durations:
            try:
                duration = float(durations[0])
            except (TypeError, ValueError):
                pass

    subtitles = []
    for index, stream in enumerate(streams):
        if stream.get("codec_type") != "subtitle":
            continue
        tags = stream.get("tags") or {}
        subtitles.append({
            "track_index": index,
            "language": tags.get("language"),
            "title": tags.get("title") or tags.get("handler_name"),
            "codec": stream.get("codec_name"),
        })

    return {
        "duration_seconds": duration,
        "width": video.get("width") if video else None,
        "height": video.get("height") if video else None,
        "video_codec": video.get("codec_name") if video else None,
        "audio_codecs": json.dumps(audio_codecs, separators=(",", ":")),
        "container_format": data.get("format", {}).get("format_name"),
        "subtitle_tracks": subtitles,
    }


def _resolve_media(database_path, media_item_id: int):
    with connect(database_path) as connection:
        row = connection.execute(
            "SELECT mi.relative_path, mi.extension, mi.missing, l.root_path, l.enabled "
            "FROM media_items mi JOIN libraries l ON l.id = mi.library_id WHERE mi.id = ?",
            (media_item_id,),
        ).fetchone()
    if row is None:
        return None
    if not row["enabled"] or row["missing"]:
        return None

    root = Path(row["root_path"]).resolve(strict=True)
    candidate = (root / row["relative_path"]).resolve(strict=True)
    candidate.relative_to(root)
    if not candidate.is_file():
        return None
    return candidate


def index_external_subtitles(database_path, media_item_id: int, media_path: Path) -> None:
    stem = media_path.stem
    with connect(database_path) as connection:
        connection.execute(
            "DELETE FROM subtitles WHERE media_item_id = ? AND source_type = 'external'",
            (media_item_id,),
        )
        for candidate in sorted(media_path.parent.iterdir(), key=lambda path: path.name.lower()):
            if not candidate.is_file() or candidate.suffix.lower() not in SUBTITLE_EXTENSIONS:
                continue
            subtitle_stem = candidate.stem.lower()
            media_stem = stem.lower()
            if subtitle_stem != media_stem and not subtitle_stem.startswith(media_stem + ".") and not subtitle_stem.startswith(media_stem + "_") and not subtitle_stem.startswith(media_stem + "-"):
                continue
            try:
                root_row = connection.execute(
                    "SELECT l.root_path FROM media_items mi JOIN libraries l ON l.id = mi.library_id WHERE mi.id = ?",
                    (media_item_id,),
                ).fetchone()
                relative_path = candidate.resolve().relative_to(Path(root_row["root_path"]).resolve()).as_posix()
            except (ValueError, RuntimeError, OSError):
                continue

            language, title = infer_language(candidate.name)
            connection.execute(
                "INSERT OR IGNORE INTO subtitles "
                "(media_item_id, source_type, relative_path, language, title) "
                "VALUES (?, 'external', ?, ?, ?)",
                (media_item_id, relative_path, language, title),
            )
        connection.commit()


def enrich_media(database_path, media_item_id: int) -> dict:
    now = utc_now()
    with connect(database_path) as connection:
        connection.execute(
            "UPDATE enrichment_jobs SET status = 'running', attempts = attempts + 1, started_at = ? WHERE media_item_id = ?",
            (now, media_item_id),
        )
        connection.commit()

    media_path = _resolve_media(database_path, media_item_id)
    if media_path is None:
        status = "failed"
        error = "Media file is missing or library is disabled"
        result = {"status": status, "error": error}
        with connect(database_path) as connection:
            connection.execute(
                "UPDATE enrichment_jobs SET status = ?, finished_at = ?, error = ? WHERE media_item_id = ?",
                (status, utc_now(), error, media_item_id),
            )
            connection.commit()
        return result

    try:
        index_external_subtitles(database_path, media_item_id, media_path)
        metadata = probe_media(media_path)
        with connect(database_path) as connection:
            connection.execute(
                "INSERT INTO media_metadata "
                "(media_item_id, duration_seconds, width, height, video_codec, audio_codecs, container_format, probed_at, probe_status, probe_error) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'success', NULL) "
                "ON CONFLICT(media_item_id) DO UPDATE SET "
                "duration_seconds = excluded.duration_seconds, width = excluded.width, height = excluded.height, "
                "video_codec = excluded.video_codec, audio_codecs = excluded.audio_codecs, "
                "container_format = excluded.container_format, probed_at = excluded.probed_at, "
                "probe_status = 'success', probe_error = NULL",
                (
                    media_item_id,
                    metadata["duration_seconds"],
                    metadata["width"],
                    metadata["height"],
                    metadata["video_codec"],
                    metadata["audio_codecs"],
                    metadata["container_format"],
                    now,
                ),
            )
            connection.execute(
                "UPDATE media_items SET duration_seconds = ?, width = ?, height = ?, updated_at = ? WHERE id = ?",
                (
                    int(metadata["duration_seconds"]) if metadata["duration_seconds"] is not None else None,
                    metadata["width"],
                    metadata["height"],
                    now,
                    media_item_id,
                ),
            )
            connection.execute(
                "DELETE FROM subtitles WHERE media_item_id = ? AND source_type = 'embedded'",
                (media_item_id,),
            )
            for track in metadata["subtitle_tracks"]:
                connection.execute(
                    "INSERT OR IGNORE INTO subtitles "
                    "(media_item_id, source_type, relative_path, language, title, track_index) "
                    "VALUES (?, 'embedded', NULL, ?, ?, ?)",
                    (
                        media_item_id,
                        track["language"],
                        track["title"],
                        track["track_index"],
                    ),
                )
            connection.commit()
        with connect(database_path) as connection:
            connection.execute(
                "UPDATE enrichment_jobs SET status = 'success', finished_at = ?, error = NULL WHERE media_item_id = ?",
                (utc_now(), media_item_id),
            )
            connection.commit()
        return {"media_item_id": media_item_id, "status": "success"}

    except Exception as error:
        message = str(error)[:2000]
        with connect(database_path) as connection:
            connection.execute(
                "INSERT INTO media_metadata "
                "(media_item_id, probed_at, probe_status, probe_error) VALUES (?, ?, 'failed', ?) "
                "ON CONFLICT(media_item_id) DO UPDATE SET probed_at = excluded.probed_at, probe_status = 'failed', probe_error = excluded.probe_error",
                (media_item_id, now, message),
            )
            connection.execute(
                "UPDATE enrichment_jobs SET status = 'failed', finished_at = ?, error = ? WHERE media_item_id = ?",
                (utc_now(), message, media_item_id),
            )
            connection.commit()
        return {"media_item_id": media_item_id, "status": "failed", "error": message}


def process_enrichment_queue(database_path, limit: int = 20) -> list[dict]:
    with connect(database_path) as connection:
        rows = connection.execute(
            "SELECT media_item_id FROM enrichment_jobs WHERE status = 'queued' ORDER BY queued_at, id LIMIT ?",
            (limit,),
        ).fetchall()
    return [enrich_media(database_path, int(row["media_item_id"])) for row in rows]
