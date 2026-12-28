CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY,
    upload_id TEXT NOT NULL UNIQUE,
    nickname TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    thumbnail BLOB NOT NULL,
    image BLOB NOT NULL
);
PRAGMA user_version = 1;
