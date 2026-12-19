CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE libraries (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    root_path TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_scan_at TEXT,
    last_scan_status TEXT,
    last_scan_message TEXT
);

CREATE TABLE media_items (
    id INTEGER PRIMARY KEY,
    library_id INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    relative_path TEXT NOT NULL,
    display_name TEXT NOT NULL,
    media_type TEXT NOT NULL,
    extension TEXT NOT NULL,
    size_bytes INTEGER,
    modified_at INTEGER,
    duration_seconds INTEGER,
    width INTEGER,
    height INTEGER,
    missing INTEGER NOT NULL DEFAULT 0,
    scan_generation INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(library_id, relative_path)
);

CREATE TABLE series (
    id INTEGER PRIMARY KEY,
    media_item_id INTEGER NOT NULL UNIQUE
        REFERENCES media_items(id) ON DELETE CASCADE,
    title TEXT NOT NULL
);

CREATE TABLE episodes (
    id INTEGER PRIMARY KEY,
    media_item_id INTEGER NOT NULL UNIQUE
        REFERENCES media_items(id) ON DELETE CASCADE,
    series_id INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
    season_number INTEGER,
    episode_number INTEGER
);

CREATE TABLE subtitle_tracks (
    id INTEGER PRIMARY KEY,
    media_item_id INTEGER NOT NULL
        REFERENCES media_items(id) ON DELETE CASCADE,
    relative_path TEXT NOT NULL,
    language TEXT,
    title TEXT
);

CREATE TABLE playback_state (
    media_item_id INTEGER PRIMARY KEY
        REFERENCES media_items(id) ON DELETE CASCADE,
    position_seconds INTEGER NOT NULL DEFAULT 0,
    completed INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE scan_jobs (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    discovered INTEGER NOT NULL DEFAULT 0,
    added INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0,
    missing INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX idx_media_name ON media_items(display_name);
CREATE INDEX idx_media_type ON media_items(media_type);
CREATE INDEX idx_media_library ON media_items(library_id);
CREATE INDEX idx_episodes_series
    ON episodes(series_id, season_number, episode_number);
