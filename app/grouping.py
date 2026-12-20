import sqlite3

from app.parser import parse_episode, parse_movie


def sync_media_grouping(connection: sqlite3.Connection, library_id: int, media_item_id: int, relative_path: str, media_type: str) -> None:
    if media_type == "episode":
        info = parse_episode(relative_path)
        if info is None:
            connection.execute("DELETE FROM episodes WHERE media_item_id = ?", (media_item_id,))
            return

        connection.execute(
            "INSERT INTO series (library_id, title, sort_title) VALUES (?, ?, ?) "
            "ON CONFLICT(library_id, title) DO UPDATE SET sort_title = COALESCE(series.sort_title, excluded.sort_title)",
            (library_id, info.series_title, info.series_title.casefold()),
        )
        series = connection.execute(
            "SELECT id FROM series WHERE library_id = ? AND title = ?",
            (library_id, info.series_title),
        ).fetchone()
        if series is None:
            return

        connection.execute(
            "INSERT INTO episodes (media_item_id, series_id, season_number, episode_number, sort_name) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(media_item_id) DO UPDATE SET "
            "series_id = excluded.series_id, season_number = excluded.season_number, "
            "episode_number = excluded.episode_number, sort_name = excluded.sort_name",
            (
                media_item_id,
                int(series["id"]),
                info.season_number,
                info.episode_number,
                relative_path,
            ),
        )
    else:
        connection.execute("DELETE FROM episodes WHERE media_item_id = ?", (media_item_id,))
