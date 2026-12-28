BEGIN IMMEDIATE;
CREATE TABLE guests (
    id INTEGER PRIMARY KEY,
    guest_key TEXT NOT NULL UNIQUE,
    nickname TEXT NOT NULL
);

-- The upload ID is the 32-character guest key followed by a UUID.
-- Use an expression index to keep incremental BLOB access available for ZIP exports.
CREATE INDEX photos_by_guest ON photos(substr(upload_id, 1, 32), challenge_id);

-- Only contributing sessions left a record before v4.
INSERT INTO guests (guest_key, nickname)
SELECT latest.guest_key, p.nickname
FROM (SELECT substr(upload_id, 1, 32) AS guest_key, max(id) AS last_id FROM photos GROUP BY guest_key) latest
JOIN photos p ON p.id = latest.last_id
ORDER BY p.id;

PRAGMA user_version = 4;
COMMIT;
