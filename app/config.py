import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent
DATABASE_PATH = Path(os.getenv("MEDIA_DATABASE_PATH", BASE_DIR / "data" / "media.db")).expanduser()
MEDIA_ROOT = Path(os.getenv("MEDIA_ROOT", BASE_DIR / "media")).expanduser()
SCAN_INTERVAL_HOURS = float(os.getenv("MEDIA_SCAN_INTERVAL_HOURS", "6"))
STALE_SCAN_HOURS = float(os.getenv("MEDIA_STALE_SCAN_HOURS", "24"))
STALE_RETENTION_DAYS = int(os.getenv("MEDIA_STALE_RETENTION_DAYS", "30"))
SUPPORTED_EXTENSIONS = {".mkv", ".mp4"}
