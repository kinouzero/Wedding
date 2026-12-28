"""SQLite migrations and request-scoped connections for the album."""

import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from flask import current_app, g

BASE = Path(__file__).resolve().parent
MIGRATIONS = (
    "schema.sql",
    "migrate-v2.sql",
    "migrate-v3.sql",
    "migrate-v4.sql",
    "migrate-v5.sql",
)


def init_database(app, path):
    with closing(sqlite3.connect(path, timeout=10)) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if not 0 <= version <= len(MIGRATIONS):
            raise ValueError("Unsupported database version")
        for script in MIGRATIONS[version:]:
            db.executescript((BASE / script).read_text(encoding="utf-8"))
        db.execute("PRAGMA journal_mode=WAL")
    app.config["DATABASE"] = path
    app.teardown_appcontext(close_database)


def database():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"], timeout=10)
        g.db.row_factory = sqlite3.Row
    return g.db


def close_database(_error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def album_version(db):
    return tuple(
        db.execute("SELECT last_id, deletion_revision FROM album_state").fetchone()
    )


def fingerprint(upload_id):
    return sha256(upload_id.encode()).digest()


def delete_photos(db, ids):
    """Delete the entire selection or roll back if any photo has gone."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        removed = db.execute(
            "DELETE FROM photos WHERE id IN (SELECT value FROM json_each(?)) "
            "RETURNING upload_id",
            (json.dumps(ids),),
        ).fetchall()
        if len(removed) != len(ids):
            db.rollback()
            return False
        db.executemany(
            "INSERT INTO deleted_uploads(fingerprint) VALUES (?)",
            ((fingerprint(row[0]),) for row in removed),
        )
        db.execute("UPDATE album_state SET deletion_revision=deletion_revision+1")
    return True
