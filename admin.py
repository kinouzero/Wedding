"""Password-protected management for the single album."""

import json
import secrets
import time
from threading import Lock

from flask import (
    Blueprint,
    abort,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
)

from exports import Exports
from gallery import image
from storage import database, delete_photos

SESSION_SECONDS = 3600
GUEST_PAGE = 25
BATCH_LIMIT = 200


def dashboard(challenges, page):
    """Read one consistent snapshot, without fetching photo data."""
    db = database()
    db.execute("BEGIN")
    registered = db.execute("SELECT COUNT(*) FROM guests").fetchone()[0]
    pages = max(1, (registered + GUEST_PAGE - 1) // GUEST_PAGE)
    if not 1 <= page <= pages:
        abort(404)

    counts = dict(
        db.execute("SELECT challenge_id, COUNT(*) FROM photos GROUP BY challenge_id")
    )
    participants = db.execute(
        """
        WITH selected AS (
            SELECT id, guest_key, nickname FROM guests ORDER BY id LIMIT ? OFFSET ?
        )
        SELECT g.nickname, COUNT(p.id) AS photos,
               COUNT(DISTINCT p.challenge_id) FILTER (
                   WHERE p.challenge_id IN (SELECT value FROM json_each(?))
               ) AS completed
        FROM selected AS g
        -- Unary + removes column affinity so SQLite can probe the expression index.
        LEFT JOIN photos AS p ON substr(p.upload_id, 1, 32) = +g.guest_key
        GROUP BY g.id ORDER BY g.id
        """,
        (GUEST_PAGE, (page - 1) * GUEST_PAGE, json.dumps(list(challenges))),
    ).fetchall()
    return {
        "registered": registered,
        "participants": participants,
        "page": page,
        "pages": pages,
        "photos": sum(counts.values()),
        "untagged": counts.get(None, 0),
        "completed": sum(key in counts for key in challenges),
        "challenges": [
            (label, counts.get(key, 0)) for key, label in challenges.items()
        ],
    }


def admin_routes(password, gallery, limit):
    admin = Blueprint("admin", __name__, url_prefix="/admin")
    sessions = {}
    lock = Lock()
    exports = Exports()

    @admin.before_app_request
    def load_admin():
        if request.blueprint == admin.name or request.endpoint == "invitation":
            with lock:
                g.is_admin = sessions.get(session.get("admin_id"), 0) > time.monotonic()

    @admin.before_request
    def authorize():
        if request.method == "POST":
            request.max_content_length = 8192
        if request.endpoint not in ("admin.home", "admin.login") and not g.is_admin:
            abort(401)

    @admin.get("/dashboard", defaults={"section": "dashboard"})
    @admin.get("/qr", defaults={"section": "qr"})
    @admin.get("/gallery", defaults={"section": "photos"})
    @admin.get("", strict_slashes=False)
    def home(section=None):
        if section is None:
            return redirect("/admin/dashboard")
        overview = None
        if g.is_admin and section == "dashboard":
            overview = dashboard(
                gallery.challenges, request.args.get("page", 1, type=int)
            )
        return render_template(
            "admin.html",
            authenticated=g.is_admin,
            section=section,
            overview=overview,
            enabled=bool(password),
            batch_limit=BATCH_LIMIT,
        )

    @admin.post("/login")
    def login():
        if not password:
            abort(403)
        limit(("admin", request.remote_addr), 10)
        data = request.get_json()
        supplied = data.get("password") if isinstance(data, dict) else None
        if not isinstance(supplied, str) or not secrets.compare_digest(
            supplied.encode("utf-8", "surrogatepass"), password.encode()
        ):
            abort(401)
        now = time.monotonic()
        with lock:
            for key, expiry in list(sessions.items()):
                if expiry <= now:
                    del sessions[key]
            sessions.pop(session.get("admin_id"), None)
            if len(sessions) >= 100:
                abort(429)
            session["admin_id"] = secrets.token_urlsafe(32)
            sessions[session["admin_id"]] = now + SESSION_SECONDS
        return "", 204

    @admin.post("/logout")
    def logout():
        with lock:
            sessions.pop(session.pop("admin_id", None), None)
        return "", 204

    @admin.get("/photos")
    def photos():
        return jsonify(
            **gallery.listing(),
            total=database().execute("SELECT COUNT(*) FROM photos").fetchone()[0],
        )

    @admin.get("/photos/<int:photo_id>/<kind>")
    def preview(photo_id, kind):
        return image(photo_id, kind)

    @admin.post("/export")
    def prepare_export():
        return exports.prepare(current_app.config["DATABASE"])

    @admin.get("/album.zip")
    def download():
        return exports.download(current_app.config["DATABASE"])

    @admin.post("/delete")
    def delete():
        data = request.get_json()
        ids = data.get("ids") if isinstance(data, dict) else None
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= BATCH_LIMIT
            or any(type(i) is not int or not 0 < i < 2**63 for i in ids)
            or len(set(ids)) != len(ids)
        ):
            abort(400)
        if not delete_photos(database(), ids):
            abort(409)
        exports.invalidate()
        current_app.logger.info("Administrator deleted %d photos", len(ids))
        return jsonify(deleted=len(ids))

    return admin
