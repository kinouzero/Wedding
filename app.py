import io
import os
import secrets
import time
import unicodedata
from datetime import timedelta
from threading import Lock
from urllib.parse import urlsplit
from uuid import UUID

from flask import Flask, Response, abort, g, jsonify, render_template, request, session
from waitress import create_server
from werkzeug.exceptions import HTTPException

from admin import admin_routes
from challenges import load_challenges
from gallery import Gallery, image
from invitations import invitation_png
from photos import MAX_BYTES, prepare
from storage import BASE, database, fingerprint, init_database

PAGE = 30


def private_value(directory, name):
    path = directory / name
    if not path.exists():
        with path.open("x") as file:
            file.write(secrets.token_urlsafe(32))
    value = path.read_text().strip()
    if len(value) < 40 or not value.isascii():
        raise ValueError(f"Invalid {name} file")
    return value


def already_uploaded(db, upload_id):
    if db.execute("SELECT 1 FROM photos WHERE upload_id=?", (upload_id,)).fetchone():
        return True
    if db.execute(
        "SELECT 1 FROM deleted_uploads WHERE fingerprint=?", (fingerprint(upload_id),)
    ).fetchone():
        abort(410)
    return False


def create_app(
    directory,
    origin="http://localhost:8766",
    *,
    challenge_file=BASE / "challenges.json",
):
    app = Flask(__name__)
    challenges = load_challenges(challenge_file)
    gallery = Gallery(challenges, PAGE)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    public = urlsplit(origin)
    if (
        not public.hostname
        or public.username is not None
        or public.path
        or public.query
        or public.fragment
        or public.scheme not in ("http", "https")
    ):
        raise ValueError("Expected an origin without a path")
    app.config.update(
        SECRET_KEY=private_value(directory, "session-key"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=public.scheme == "https",
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_NAME="wedding_session",
        PERMANENT_SESSION_LIFETIME=timedelta(days=2),
        SESSION_REFRESH_EACH_REQUEST=False,
        MAX_CONTENT_LENGTH=MAX_BYTES,
        TRUSTED_HOSTS=[public.hostname],
    )
    invite = private_value(directory, "invite")
    qr = invitation_png(f"{origin}/#{invite}")
    (directory / "invitation.png").write_bytes(qr)
    init_database(app, directory / "album.sqlite")

    counts = {}
    lock = Lock()
    window = 0

    def limit(key, maximum):
        nonlocal window
        with lock:
            minute = int(time.monotonic() // 60)
            if window != minute:
                counts.clear()
                window = minute
            if len(counts) >= 5000 or counts.get(key, 0) >= maximum:
                abort(429)
            counts[key] = counts.get(key, 0) + 1

    @app.before_request
    def guard():
        if request.method == "POST":
            if request.headers.get("X-Album") != "1":
                abort(403)
            if request.endpoint in ("accept", "identify"):
                request.max_content_length = 1024
                limit(request.remote_addr, 300)
        if request.endpoint in ("photos", "upload", "image") and not session.get(
            "nickname"
        ):
            abort(401)

    @app.after_request
    def secure(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; "
            "object-src 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.errorhandler(HTTPException)
    def failure(error):
        response = error.get_response()
        response.data = app.json.dumps({"error": error.code})
        response.mimetype = "application/json"
        return response

    @app.get("/health")
    def health():
        database().execute("SELECT id FROM photos LIMIT 1").fetchone()
        return "", 204

    @app.context_processor
    def event():
        return {
            "first": os.getenv("FIRST_NAME", "Camille"),
            "second": os.getenv("SECOND_NAME", "Louis"),
            "date": os.getenv("WEDDING_DATE", "12 juin 2027"),
            "preview": public.hostname in ("127.0.0.1", "localhost", "::1"),
        }

    @app.get("/")
    def home():
        return render_template(
            "index.html",
            invited=session.get("invited", False),
            nickname=session.get("nickname", ""),
        )

    @app.post("/api/invite")
    def accept():
        data = request.get_json()
        token = data.get("token") if isinstance(data, dict) else None
        if (
            not isinstance(token, str)
            or not token.isascii()
            or not secrets.compare_digest(token, invite)
        ):
            abort(403)
        session.permanent = True
        session["invited"] = True
        return "", 204

    @app.get("/invitation.png")
    def invitation():
        if not g.is_admin:
            abort(403)
        if request.args.get("motif", "heart") != "heart":
            abort(404)
        return Response(qr, mimetype="image/png")

    @app.post("/api/guest")
    def identify():
        if not session.get("invited"):
            abort(403)
        data = request.get_json()
        name = data.get("nickname") if isinstance(data, dict) else None
        if not isinstance(name, str):
            abort(400)
        name = unicodedata.normalize("NFC", name.strip())
        if (
            not name
            or len(name) > 32
            or any(unicodedata.category(c) in ("Cc", "Cs") for c in name)
        ):
            abort(400)
        guest = session.get("guest") or secrets.token_hex(16)
        db = database()
        with db:
            db.execute(
                "INSERT INTO guests(guest_key, nickname) VALUES (?, ?) "
                "ON CONFLICT(guest_key) DO UPDATE SET nickname=excluded.nickname "
                "WHERE guests.nickname <> excluded.nickname",
                (guest, name),
            )
        session.update(guest=guest, nickname=name)
        return jsonify(nickname=name)

    @app.get("/api/photos")
    def photos():
        return gallery.listing(request.args.get("version"))

    app.add_url_rule("/api/photos/<int:photo_id>/<kind>", view_func=image)

    @app.post("/api/photos")
    def upload():
        limit(session["guest"], 60)
        try:
            upload_id = session["guest"] + str(
                UUID(request.headers.get("X-Upload-Id", ""))
            )
        except ValueError:
            abort(400)
        db = database()
        if already_uploaded(db, upload_id):
            return "", 204
        challenge = request.headers.get("X-Challenge") or None
        if challenge is not None and challenge not in challenges:
            abort(400)
        full, thumbnail = prepare(io.BytesIO(request.get_data(cache=False)))
        with db:
            db.execute("BEGIN IMMEDIATE")
            # Another request can finish or be moderated during conversion.
            if already_uploaded(db, upload_id):
                return "", 204
            # Count occupied pages, including WAL changes, and allow reuse after deletion.
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            free = db.execute("PRAGMA freelist_count").fetchone()[0]
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            if (pages - free) * page_size + len(full) + len(thumbnail) > 10 * 1024**3:
                return jsonify(error=507), 507
            # A still-valid session from before v4 may be uploading for the first time.
            db.execute(
                "INSERT INTO guests(guest_key, nickname) VALUES (?, ?) "
                "ON CONFLICT(guest_key) DO NOTHING",
                (session["guest"], session["nickname"]),
            )
            db.execute("UPDATE album_state SET last_id=last_id+1")
            db.execute(
                "INSERT INTO photos(id,upload_id,nickname,created_at,thumbnail,image,challenge_id,challenge_label) "
                "VALUES((SELECT last_id FROM album_state),?,?,?,?,?,?,?)",
                (
                    upload_id,
                    session["nickname"],
                    int(time.time()),
                    thumbnail,
                    full,
                    challenge,
                    challenges.get(challenge),
                ),
            )
        return "", 204

    app.register_blueprint(
        admin_routes(
            os.getenv("ADMIN_PASSWORD", "").strip(),
            gallery,
            limit,
        )
    )
    return app


if __name__ == "__main__":
    album = create_app(BASE / "instance", os.environ["ALBUM_URL"].rstrip("/"))
    create_server(
        album, listen="0.0.0.0:8766", threads=8, max_request_body_size=MAX_BYTES + 1
    ).run()
