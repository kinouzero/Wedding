BEGIN IMMEDIATE;
ALTER TABLE photos ADD COLUMN challenge_id TEXT;
ALTER TABLE photos ADD COLUMN challenge_label TEXT;
CREATE INDEX photos_by_challenge ON photos(challenge_id) WHERE challenge_id IS NOT NULL;
PRAGMA user_version = 2;
COMMIT;
