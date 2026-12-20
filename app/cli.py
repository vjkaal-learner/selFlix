import argparse
import json
from pathlib import Path

from app.config import DATABASE_PATH
from app.db import run_migrations
from app.scanner import add_library, scan_all, scan_library
from app.enrichment import process_enrichment_queue


def main() -> int:
    parser = argparse.ArgumentParser(description="Media library maintenance")
    subparsers = parser.add_subparsers(dest="command", required=True)

    add_parser = subparsers.add_parser("add-library", help="Register a symlinked library")
    add_parser.add_argument("--name", required=True)
    add_parser.add_argument("--root", required=True)

    subparsers.add_parser("migrate", help="Run database migrations")

    scan_parser = subparsers.add_parser("scan", help="Scan enabled libraries")
    scan_parser.add_argument("--library-id", type=int)

    enrich_parser = subparsers.add_parser("enrich", help="Process queued ffprobe/subtitle jobs")
    enrich_parser.add_argument("--limit", type=int, default=20)

    args = parser.parse_args()

    if args.command == "migrate":
        run_migrations(DATABASE_PATH)
        print(json.dumps({"database": str(DATABASE_PATH), "status": "ok"}))
        return 0

    if args.command == "add-library":
        run_migrations(DATABASE_PATH)
        library_id = add_library(DATABASE_PATH, args.name, args.root)
        print(json.dumps({"id": library_id, "name": args.name, "root": str(Path(args.root).resolve())}))
        return 0

    run_migrations(DATABASE_PATH)
    if args.command == "enrich":
        result = process_enrichment_queue(DATABASE_PATH, args.limit)
        print(json.dumps(result))
        return 0

    if args.library_id:
        result = scan_library(DATABASE_PATH, args.library_id)
    else:
        result = scan_all(DATABASE_PATH)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
