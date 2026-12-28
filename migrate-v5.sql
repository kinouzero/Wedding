BEGIN IMMEDIATE;

-- Challenge labels follow the image BLOB in the original table. Keep the
-- entire gallery row in an index so listing a page never walks the BLOB.
CREATE INDEX photos_for_gallery ON photos(id, nickname, created_at, challenge_id, challenge_label);

-- Remember a retry token without keeping the guest key or deleted image.
CREATE TABLE deleted_uploads (
    fingerprint BLOB PRIMARY KEY CHECK(length(fingerprint) = 32)
) WITHOUT ROWID;

PRAGMA user_version = 5;
COMMIT;
