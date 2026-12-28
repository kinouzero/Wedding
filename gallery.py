"""Paginated metadata and photo responses shared by guests and administrators."""

import json
import secrets
import sqlite3
from contextlib import ExitStack, closing

from flask import Response, abort, current_app, request
from werkzeug.wsgi import FileWrapper

from storage import album_version, database

CHUNK = 256 * 1024


def gallery_cursor():
    after = "after" in request.args
    if after and "before" in request.args:
        abort(400)
    value = request.args.get("after" if after else "before", str(2**63 - 1))
    if (
        not value.isascii()
        or not value.isdecimal()
        or len(value) > 19
        or int(value) >= 2**63
    ):
        abort(400)
    return after, int(value)


class Gallery:
    def __init__(self, challenges, page_size):
        self.challenges = challenges
        self.challenge_ids = json.dumps(list(challenges))
        self.page_size = page_size
        # A restart may change the checklist without touching the database.
        self.generation = secrets.token_hex(8)

    def checklist(self, db):
        completed = {
            row[0]
            for row in db.execute(
                "SELECT value FROM json_each(?) AS challenge WHERE EXISTS "
                "(SELECT 1 FROM photos WHERE challenge_id = challenge.value)",
                (self.challenge_ids,),
            )
        }
        return [
            {"id": key, "label": label, "done": key in completed}
            for key, label in self.challenges.items()
        ]

    def listing(self, since=None):
        after, cursor = gallery_cursor()
        db = database()
        db.execute("BEGIN")
        last_id, revision = album_version(db)
        version = f"{self.generation}-{last_id}-{revision}"
        # Never suppress pending pages, even if they share the same version.
        if after and cursor >= last_id and since == version:
            return "", 204
        query = (
            "SELECT id,nickname,created_at,challenge_id,challenge_label FROM photos WHERE id > ? ORDER BY id ASC LIMIT ?"
            if after
            else "SELECT id,nickname,created_at,challenge_id,challenge_label FROM photos WHERE id < ? ORDER BY id DESC LIMIT ?"
        )
        rows = db.execute(query, (cursor, self.page_size + 1)).fetchall()
        if after and not rows and since == version:
            # The highest assigned ID may belong to a deleted photo.
            return "", 204
        items = []
        for row in rows[: self.page_size]:
            item = dict(row)
            item["challenge_label"] = self.challenges.get(
                row["challenge_id"], row["challenge_label"]
            )
            items.append(item)
        return {
            "items": items,
            "revision": revision,
            "version": version,
            "more": len(rows) > self.page_size,
            "challenges": self.checklist(db),
        }


def image(photo_id, kind):
    if kind not in ("thumb", "full") or photo_id >= 2**63:
        abort(404)
    if kind == "thumb":
        row = (
            database()
            .execute("SELECT thumbnail FROM photos WHERE id=?", (photo_id,))
            .fetchone()
        )
        if not row:
            abort(404)
        return Response(row[0], mimetype="image/jpeg")

    # A full JPEG can be tens of MiB. Its read snapshot must outlive the
    # Flask request and close on completion, HEAD or client disconnect.
    with ExitStack() as cleanup:
        db = cleanup.enter_context(
            closing(sqlite3.connect(current_app.config["DATABASE"], timeout=10))
        )
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM photos WHERE id=?", (photo_id,)).fetchone():
            abort(404)
        blob = db.blobopen("photos", "image", photo_id, readonly=True)
        if len(blob) <= CHUNK:
            return Response(blob.read(), mimetype="image/jpeg")
        response = Response(FileWrapper(blob, CHUNK), mimetype="image/jpeg")
        response.content_length = len(blob)
        response.call_on_close(cleanup.pop_all().close)
        return response
