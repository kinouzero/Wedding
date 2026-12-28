BEGIN IMMEDIATE;
-- Retain a high-water mark without rebuilding the table of photo blobs.
CREATE TABLE album_state (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    last_id INTEGER NOT NULL,
    deletion_revision INTEGER NOT NULL
);
INSERT INTO album_state SELECT 1, COALESCE(MAX(id), 0), 0 FROM photos;
PRAGMA user_version = 3;
COMMIT;
