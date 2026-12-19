#!/usr/bin/env python3

import argparse
import sys
from pathlib import Path


def create_media_symlink(folder_path: str) -> Path:
    source = Path(folder_path).expanduser().resolve()
    if not source.is_dir():
        raise ValueError(f"Not a directory: {source}")

    media_dir = Path.cwd() / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    link = media_dir / source.name

    if link.exists() or link.is_symlink():
        raise FileExistsError(f"Symlink destination already exists: {link}")

    link.symlink_to(source, target_is_directory=True)
    return link


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create a symlink to a folder inside the media directory."
    )
    parser.add_argument("folder_path", help="Path to the folder to link")
    args = parser.parse_args()

    try:
        link = create_media_symlink(args.folder_path)
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    print(f"Created symlink: {link}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
