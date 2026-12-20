ALTER TABLE episodes RENAME TO legacy_episodes;
ALTER TABLE series RENAME TO legacy_series;

CREATE TABLE series (
    id INTEGER PRIMARY KEY,
    library_id INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    sort_title TEXT,
    year INTEGER,
    UNIQUE(library_id, title)
);

CREATE TABLE episodes (
    media_item_id INTEGER PRIMARY KEY REFERENCES media_items(id) ON DELETE CASCADE,
    series_id INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
    season_number INTEGER,
    episode_number INTEGER,
    sort_name TEXT
);

INSERT OR IGNORE INTO series (library_id, title)
SELECT mi.library_id, ls.title
FROM legacy_series ls
JOIN media_items mi ON mi.id = ls.media_item_id;

INSERT OR IGNORE INTO episodes (media_item_id, series_id, season_number, episode_number)
SELECT le.media_item_id, s.id, le.season_number, le.episode_number
FROM legacy_episodes le
JOIN legacy_series ls ON ls.id = le.series_id
JOIN media_items mi ON mi.id = ls.media_item_id
JOIN series s ON s.library_id = mi.library_id AND s.title = ls.title;

DROP TABLE legacy_episodes;
DROP TABLE legacy_series;

CREATE TABLE media_metadata (
    media_item_id INTEGER PRIMARY KEY REFERENCES media_items(id) ON DELETE CASCADE,
    duration_seconds REAL,
    width INTEGER,
    height INTEGER,
    video_codec TEXT,
    audio_codecs TEXT,
    container_format TEXT,
    probed_at TEXT,
    probe_status TEXT,
    probe_error TEXT
);

CREATE TABLE subtitles (
    id INTEGER PRIMARY KEY,
    media_item_id INTEGER NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL CHECK(source_type IN ('external', 'embedded')),
    relative_path TEXT,
    language TEXT,
    title TEXT,
    track_index INTEGER,
    UNIQUE(media_item_id, source_type, relative_path, track_index)
);

CREATE TABLE enrichment_jobs (
    id INTEGER PRIMARY KEY,
    media_item_id INTEGER NOT NULL UNIQUE REFERENCES media_items(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued', 'running', 'success', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    queued_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    error TEXT
);

CREATE INDEX idx_series_library ON series(library_id, title);
CREATE INDEX idx_episodes_series ON episodes(series_id, season_number, episode_number);
CREATE INDEX idx_subtitles_media ON subtitles(media_item_id);
CREATE INDEX idx_enrichment_status ON enrichment_jobs(status, queued_at);
