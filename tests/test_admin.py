import io
import os
import secrets
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from app import BASE, PAGE, create_app
from exports import archive as build_archive
from tests.test_album import photo

HEADERS = {"X-Album": "1"}


class AdminTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.password = secrets.token_urlsafe(16)
        with patch.dict(os.environ, ADMIN_PASSWORD=self.password):
            self.app = create_app(self.directory)
        self.app.testing = True
        self.admin = self.app.test_client()
        self.guest = self.app.test_client()
        self.guest.post(
            "/api/invite",
            json={"token": (self.directory / "invite").read_text()},
            headers=HEADERS,
        )
        self.guest.post("/api/guest", json={"nickname": "Lou"}, headers=HEADERS)

    def upload(self, challenge=""):
        response = self.guest.post(
            "/api/photos",
            data=photo(),
            headers={**HEADERS, "X-Upload-Id": uuid4().hex, "X-Challenge": challenge},
        )
        self.assertEqual(response.status_code, 204)

    def login(self):
        response = self.admin.post(
            "/admin/login", json={"password": self.password}, headers=HEADERS
        )
        self.assertEqual(response.status_code, 204)

    def remove(self, ids):
        return self.admin.post("/admin/delete", json={"ids": ids}, headers=HEADERS)

    def test_invitation_image_requires_admin_even_with_an_invited_guest(self):
        self.assertNotIn(b"/invitation.png", self.guest.get("/").data)
        self.assertNotIn(b"/invitation.png", self.guest.get("/admin/qr").data)
        self.assertEqual(self.guest.get("/invitation.png").status_code, 403)
        self.assertEqual(self.guest.get("/invitation.png?motif=heart").status_code, 403)
        self.login()
        for motif in ("classic", "rings", "unknown"):
            self.assertEqual(
                self.admin.get(f"/invitation.png?motif={motif}").status_code, 404
            )
        self.assertIn(b"/invitation.png", self.admin.get("/admin/qr").data)
        qr = self.admin.get("/invitation.png")
        self.assertEqual(qr.mimetype, "image/png")
        self.assertIn("no-store", qr.headers["Cache-Control"])
        self.assertEqual(qr.data, self.admin.get("/invitation.png?motif=heart").data)
        self.assertEqual(qr.data, (self.directory / "invitation.png").read_bytes())
        self.admin.post("/admin/logout", headers=HEADERS)
        self.assertEqual(self.admin.get("/invitation.png").status_code, 403)

    def test_guest_and_anonymous_cannot_manage(self):
        self.upload()
        for client in (self.guest, self.admin):
            self.assertEqual(
                client.post("/admin/export", headers=HEADERS).status_code, 401
            )
            for path in (
                "/admin/album.zip",
                "/admin/photos",
                "/admin/photos/1/thumb",
                "/admin/photos/1/full",
            ):
                self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(
                client.post(
                    "/admin/delete", json={"ids": [1]}, headers=HEADERS
                ).status_code,
                401,
            )
        self.assertEqual(self.guest.get("/api/photos/1/full").status_code, 200)
        login = self.admin.get("/admin", follow_redirects=True)
        self.assertIn(b'id="authenticate"', login.data)
        self.assertNotIn(self.password.encode(), login.data)
        self.login()
        self.assertEqual(
            self.admin.post("/admin/delete", json={"ids": [1]}).status_code, 403
        )
        self.assertEqual(self.admin.get("/api/photos").status_code, 401)

    def test_disabled_password_fails_closed(self):
        with patch.dict(os.environ, ADMIN_PASSWORD=""):
            client = create_app(self.directory).test_client()
        self.assertEqual(
            client.post(
                "/admin/login", json={"password": ""}, headers=HEADERS
            ).status_code,
            403,
        )
        self.assertEqual(client.get("/admin/photos").status_code, 401)

    @patch("admin.time.monotonic", return_value=60)
    def test_login_throttle_logout_and_expiry(self, clock):
        for _ in range(10):
            response = self.admin.post(
                "/admin/login", json={"password": "wrong"}, headers=HEADERS
            )
            self.assertEqual(response.status_code, 401)
        self.assertEqual(
            self.admin.post(
                "/admin/login", json={"password": self.password}, headers=HEADERS
            ).status_code,
            429,
        )
        clock.return_value = 120
        self.login()
        old = self.admin.get_cookie("wedding_session").value
        self.assertEqual(
            self.admin.post("/admin/logout", headers=HEADERS).status_code, 204
        )
        self.admin.set_cookie("wedding_session", old)
        self.assertEqual(self.admin.get("/admin/photos").status_code, 401)
        self.login()
        clock.return_value += 3601
        self.assertEqual(self.admin.get("/admin/photos").status_code, 401)

    def test_zip_contains_all_full_images_even_beyond_first_page(self):
        self.login()
        for _ in range(PAGE + 1):
            self.upload()
        response = self.admin.get("/admin/album.zip")
        self.addCleanup(response.close)
        self.assertEqual(response.mimetype, "application/zip")
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.admin.get("/admin/album.zip").status_code, 409)
        self.assertEqual(
            self.admin.post("/admin/export", headers=HEADERS).status_code, 409
        )
        # Changes after streaming begins must not change this download.
        self.assertEqual(self.remove([2]).status_code, 200)
        self.upload()
        with ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(len(archive.namelist()), PAGE + 1)
            self.assertIsNone(archive.testzip())
            self.assertEqual(
                archive.read("photo-000001.jpg"),
                self.guest.get("/api/photos/1/full").data,
            )
            self.assertIn("photo-000002.jpg", archive.namelist())
        response.close()
        with (
            self.admin.get("/admin/album.zip") as second,
            ZipFile(io.BytesIO(second.data)) as archive,
        ):
            self.assertNotIn("photo-000002.jpg", archive.namelist())

    def test_deletion_is_atomic_and_ids_are_not_reused(self):
        self.login()
        for _ in range(3):
            self.upload()
        for bad in (
            None,
            [],
            ["1"],
            [True],
            [0],
            [-1],
            [2, 2],
            [2**63],
            list(range(1, 202)),
        ):
            self.assertEqual(self.remove(bad).status_code, 400)
        self.assertEqual(self.remove([1, 100]).status_code, 409)
        self.assertEqual(self.admin.get("/admin/photos").json["total"], 3)
        self.assertEqual(self.remove([3]).json, {"deleted": 1})
        self.assertEqual(self.remove([1, 2]).json, {"deleted": 2})
        self.assertEqual(self.guest.get("/api/photos/2/thumb").status_code, 404)
        self.upload()
        page = self.guest.get("/api/photos").json
        self.assertEqual(page["revision"], 2)
        self.assertEqual([row["id"] for row in page["items"]], [4])
        self.assertEqual(self.remove([3]).status_code, 409)

    def test_deleted_upload_cannot_be_restored_by_a_retry(self):
        self.login()
        headers = {**HEADERS, "X-Upload-Id": uuid4().hex}
        data = photo()
        self.assertEqual(
            self.guest.post("/api/photos", data=data, headers=headers).status_code, 204
        )
        version = self.guest.get("/api/photos").json["version"]
        self.assertEqual(self.remove([1, 2]).status_code, 409)
        self.assertEqual(
            self.guest.post("/api/photos", data=data, headers=headers).status_code, 204
        )
        self.assertEqual(self.remove([1]).status_code, 200)
        page = self.guest.get(f"/api/photos?after=1&version={version}").json
        self.assertEqual(page["revision"], 1)
        self.assertEqual(page["items"], [])
        self.assertEqual(
            self.guest.get(
                "/api/photos?after=0&version=" + page["version"]
            ).status_code,
            204,
        )
        client = create_app(self.directory).test_client()
        client.set_cookie(
            "wedding_session", self.guest.get_cookie("wedding_session").value
        )
        with patch("app.prepare", side_effect=AssertionError("unexpected conversion")):
            self.assertEqual(
                client.post("/api/photos", data=data, headers=headers).status_code, 410
            )
        self.assertEqual(self.admin.get("/admin/photos").json["total"], 0)
        self.upload()
        self.assertEqual(self.guest.get("/api/photos").json["items"][0]["id"], 2)

    def test_full_photo_stream_survives_delete_and_releases_reader(self):
        self.login()
        full = photo() + bytes(2 * 1024**2)
        with patch("app.prepare", return_value=(full, photo())):
            self.upload()
        with self.guest.head("/api/photos/1/full") as head:
            self.assertEqual(head.content_length, len(full))
            self.assertEqual(head.data, b"")
        with self.guest.get("/api/photos/1/full") as download:
            chunks = iter(download.response)
            first = next(chunks)
            self.assertLess(len(first), len(full))
            self.assertEqual(self.remove([1]).status_code, 200)
            self.assertEqual(self.guest.get("/api/photos/1/full").status_code, 404)
            self.assertEqual(first + b"".join(chunks), full)
        with patch("app.prepare", return_value=(full, photo())):
            self.upload()
        with self.admin.get("/admin/photos/2/full") as interrupted:
            self.assertLess(len(next(iter(interrupted.response))), len(full))
            self.assertEqual(self.remove([2]).status_code, 200)
        with closing(sqlite3.connect(self.directory / "album.sqlite", timeout=0)) as db:
            self.assertEqual(
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0
            )

    def test_v2_upgrade_preserves_existing_ids_and_blobs(self):
        old = self.directory / "legacy"
        old.mkdir()
        data = photo()
        db = sqlite3.connect(old / "album.sqlite")
        for file in ("schema.sql", "migrate-v2.sql"):
            db.executescript((BASE / file).read_text())
        db.execute(
            "INSERT INTO photos VALUES(42,'old','Alice',123,?,?,NULL,NULL)",
            (data, data),
        )
        db.commit()
        db.close()
        with patch.dict(os.environ, ADMIN_PASSWORD=self.password):
            migrated = create_app(old)
        self.guest = migrated.test_client()
        self.admin = migrated.test_client()
        self.login()
        with (
            self.admin.get("/admin/album.zip") as response,
            ZipFile(io.BytesIO(response.data)) as bundle,
        ):
            self.assertEqual(bundle.read("photo-000042.jpg"), data)
            self.assertEqual(bundle.getinfo("photo-000042.jpg").date_time[0], 1980)
        self.guest.post(
            "/api/invite", json={"token": (old / "invite").read_text()}, headers=HEADERS
        )
        self.guest.post("/api/guest", json={"nickname": "Sam"}, headers=HEADERS)
        self.upload()
        self.assertEqual(self.guest.get("/api/photos/42/full").data, data)
        self.assertEqual(
            [p["id"] for p in self.guest.get("/api/photos").json["items"]], [43, 42]
        )

    def test_admin_opens_dashboard_and_keeps_gallery_separate(self):
        self.login()
        for path in ("/admin", "/admin/"):
            page = self.admin.get(path, follow_redirects=True)
            self.assertEqual(page.request.path, "/admin/dashboard")
            self.assertIn(b'id="dashboard"', page.data)
        self.assertIn(b'id="manage"', self.admin.get("/admin/gallery").data)

    def test_dashboard_tracks_sessions_not_names_and_escapes_guest_input(self):
        for client in (self.guest, self.admin):
            login = client.get("/admin/dashboard")
            self.assertIn(b'id="authenticate"', login.data)
            self.assertNotIn(b"guest_key", login.data)
            self.assertNotIn(b"Lou", login.data)
        self.login()
        guest = self.app.test_client()
        guest.post(
            "/api/invite",
            json={"token": (self.directory / "invite").read_text()},
            headers=HEADERS,
        )
        guest.post("/api/guest", json={"nickname": "Lou"}, headers=HEADERS)
        self.assertEqual(
            self.admin.get("/admin/dashboard").data.count(b"<bdi>Lou</bdi>"), 2
        )
        guest.post(
            "/api/guest",
            json={"nickname": "<script>alert(1)</script>"},
            headers=HEADERS,
        )
        self.upload()
        page = self.admin.get("/admin/dashboard")
        self.assertIn("no-store", page.headers["Cache-Control"])
        self.assertIn(b'id="registered">2<', page.data)
        self.assertNotIn(b"<script>alert", page.data)
        self.assertIn(b"&lt;script&gt;", page.data)
        self.assertIn(b"<td>0</td><td>0</td>", page.data)
        self.assertIn(b"<td>1</td><td>0</td>", page.data)
        self.assertNotIn(b"alert(1)", self.guest.get("/api/photos").data)
        self.admin.post("/admin/logout", headers=HEADERS)
        self.assertNotIn(b"<bdi>", self.admin.get("/admin/dashboard").data)

    def test_dashboard_paginates_without_counting_a_guest_twice(self):
        self.login()
        self.guest.post("/api/guest", json={"nickname": "Lou"}, headers=HEADERS)
        with closing(sqlite3.connect(self.directory / "album.sqlite")) as db, db:
            db.executemany(
                "INSERT INTO guests(guest_key,nickname) VALUES(?,?)",
                [(str(i), f"Guest-{i}") for i in range(25)],
            )
        first = self.admin.get("/admin/dashboard").data
        last = self.admin.get("/admin/dashboard?page=2").data
        self.assertIn(b'id="registered">26<', first)
        self.assertEqual(first.count(b"<bdi>"), 25)
        self.assertEqual(last.count(b"<bdi>"), 1)
        self.assertIn(b"Guest-24", last)
        self.assertEqual(self.admin.get("/admin/dashboard?page=3").status_code, 404)

    def test_dashboard_counts_distinct_current_challenges_and_updates_after_delete(
        self,
    ):
        config = self.directory / "prompts.json"
        config.write_text('{"toast":"Un toast","dance":"La danse"}')
        with patch.dict(os.environ, ADMIN_PASSWORD=self.password):
            app = create_app(self.directory, challenge_file=config)
        client = app.test_client()
        client.set_cookie(
            "wedding_session", self.guest.get_cookie("wedding_session").value
        )
        self.guest = client
        self.admin = app.test_client()
        self.login()
        for challenge in ("dance", "dance", "toast", ""):
            self.upload(challenge)
        first = self.admin.get("/admin/dashboard").data
        self.assertIn(b"<td>4</td><td>2</td>", first)
        self.assertIn(b'id="untagged">1<', first)
        self.assertIn(b"<strong>2 photos</strong>", first)
        self.assertEqual(self.remove([1, 2]).status_code, 200)
        changed = self.admin.get("/admin/dashboard").data
        self.assertIn(b"<td>2</td><td>1</td>", changed)
        self.assertIn(b'id="completed">1 ', changed)
        config.write_text("{}")
        with patch.dict(os.environ, ADMIN_PASSWORD=self.password):
            self.admin = create_app(self.directory, challenge_file=config).test_client()
        self.login()
        retired = self.admin.get("/admin/dashboard").data
        self.assertIn(b"<td>2</td><td>0</td>", retired)
        self.assertIn(b'id="untagged">1<', retired)
        self.assertIn(b"Aucun d", retired)

    def test_v3_migration_groups_by_session_and_preserves_photo_attribution(self):
        old = self.directory / "v3"
        old.mkdir()
        data = photo()
        db = sqlite3.connect(old / "album.sqlite")
        for file in ("schema.sql", "migrate-v2.sql", "migrate-v3.sql"):
            db.executescript((BASE / file).read_text())
        for key, name in [("a", "Lou"), ("b", "Lou"), ("a", "Marie")]:
            db.execute(
                "INSERT INTO photos(upload_id,nickname,created_at,thumbnail,image) VALUES(?,?,1700000000,?,?)",
                (key * 32 + str(uuid4()), name, data, data),
            )
        db.execute("UPDATE album_state SET last_id=3")
        db.commit()
        db.close()
        for _ in range(2):
            with patch.dict(os.environ, ADMIN_PASSWORD=self.password):
                self.admin = create_app(old).test_client()
            self.login()
            page = self.admin.get("/admin/dashboard").data
            self.assertIn(b'id="registered">2<', page)
            self.assertIn(b"Marie</bdi></th><td>2</td>", page)
            self.assertIn(b"Lou</bdi></th><td>1</td>", page)
            self.assertEqual(
                self.admin.get("/admin/photos").json["items"][-1]["nickname"], "Lou"
            )
            with (
                self.admin.get("/admin/album.zip") as response,
                ZipFile(io.BytesIO(response.data)) as archive,
            ):
                self.assertEqual(archive.read("photo-000001.jpg"), data)

    def test_resumable_zip_validates_ranges_and_invalidates_deleted_photos(self):
        self.upload()
        self.login()
        with self.admin.get("/admin/album.zip") as response:
            data = response.data
            etag = response.headers["ETag"]
            self.assertEqual(response.content_length, len(data))
            self.assertEqual(response.headers["Accept-Ranges"], "bytes")
        with patch("exports.archive", side_effect=AssertionError("cache missed")):
            with self.admin.get(
                "/admin/album.zip", headers={"Range": "bytes=120-", "If-Range": etag}
            ) as partial:
                self.assertEqual(partial.status_code, 206)
                self.assertEqual(partial.data, data[120:])
                self.assertEqual(
                    partial.headers["Content-Range"],
                    f"bytes 120-{len(data) - 1}/{len(data)}",
                )
            with self.admin.get(
                "/admin/album.zip", headers={"Range": "bytes=-42"}
            ) as tail:
                self.assertEqual(tail.data, data[-42:])
        with self.admin.get(
            "/admin/album.zip", headers={"Range": f"bytes={len(data)}-"}
        ) as bad:
            self.assertEqual(bad.status_code, 416)
            self.assertEqual(bad.headers["Content-Range"], f"bytes */{len(data)}")
        link = self.admin.post("/admin/export", headers=HEADERS).json["url"]
        self.assertEqual(self.remove([1]).status_code, 200)
        self.assertEqual(self.admin.get(link).status_code, 409)
        with self.admin.get(
            "/admin/album.zip", headers={"If-Range": etag, "Range": "bytes=10-"}
        ) as changed:
            self.assertEqual(changed.status_code, 200)
            self.assertNotEqual(changed.headers["ETag"], etag)
            with ZipFile(io.BytesIO(changed.data)) as archive:
                self.assertEqual(archive.namelist(), [])

    def test_upload_during_direct_export_keeps_the_original_snapshot_resumable(self):
        self.upload()
        self.login()

        def during_build(db):
            yield from build_archive(db)
            self.upload()

        with (
            patch("exports.archive", during_build),
            self.admin.get("/admin/album.zip") as response,
        ):
            data = response.data
            self.assertEqual(response.content_length, len(data))
            self.assertEqual(response.headers["Accept-Ranges"], "bytes")
            with ZipFile(io.BytesIO(data)) as bundle:
                self.assertEqual(bundle.namelist(), ["photo-000001.jpg"])
        with (
            self.admin.get("/admin/album.zip") as updated,
            ZipFile(io.BytesIO(updated.data)) as bundle,
        ):
            self.assertEqual(len(bundle.namelist()), 2)

    @patch("exports.Timer.start", autospec=True)
    def test_delayed_expiry_does_not_remove_a_new_snapshot(self, start):
        self.upload()
        self.login()
        with self.admin.get("/admin/album.zip") as initial:
            self.assertEqual(initial.status_code, 200)
        old_timer = start.call_args.args[0]
        self.upload()
        with self.admin.get("/admin/album.zip") as current:
            data = current.data
        link = self.admin.post("/admin/export", headers=HEADERS).json["url"]
        self.upload()
        # The old timer had already fired when its snapshot was replaced.
        old_timer.function(*old_timer.args, **old_timer.kwargs)
        with self.admin.get(link, headers={"Range": "bytes=10-"}) as resumed:
            self.assertEqual(resumed.status_code, 206)
            self.assertEqual(resumed.data, data[10:])
        self.assertEqual(self.remove([1]).status_code, 200)

    @patch("exports.Thread.start", autospec=True)
    def test_low_disk_fallback_does_not_affect_later_exports(self, start):
        self.upload()
        self.login()
        with patch("exports.shutil.disk_usage") as disk:
            disk.return_value.free = 0
            self.assertEqual(
                self.admin.post("/admin/export", headers=HEADERS).status_code, 202
            )
            start.call_args.args[0].run()
            for _ in range(2):
                poll = self.admin.post("/admin/export?poll=1", headers=HEADERS)
                self.assertEqual(poll.json["url"], "/admin/album.zip?stream=1")
            with self.admin.get("/admin/album.zip") as download:
                self.assertEqual(download.status_code, 200)
        self.assertEqual(
            self.admin.post("/admin/export", headers=HEADERS).status_code, 202
        )

    def test_low_disk_streaming_and_interrupted_transfer(self):
        self.upload()
        self.login()
        with patch("exports.shutil.disk_usage") as disk:
            disk.return_value.free = 0
            with self.admin.get("/admin/album.zip") as response:
                self.assertNotIn("Accept-Ranges", response.headers)
                self.assertEqual(response.status_code, 200)
            with (
                self.admin.get("/admin/album.zip") as response,
                ZipFile(io.BytesIO(response.data)) as archive,
            ):
                self.assertIsNone(archive.testzip())
                self.assertEqual(archive.namelist(), ["photo-000001.jpg"])
        with self.admin.get("/admin/album.zip") as response:
            self.assertEqual(response.status_code, 200)
        with self.admin.get(
            "/admin/album.zip", headers={"Range": "bytes=12-20"}
        ) as retry:
            self.assertEqual(retry.status_code, 206)
            self.assertEqual(len(retry.data), 9)
