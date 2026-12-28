import io
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import zxingcpp
from PIL import Image

from app import BASE, PAGE, create_app
from challenges import load_challenges


def photo(fmt="JPEG", size=(40, 60), exif=None):
    data = io.BytesIO()
    options = {"exif": exif} if exif else {}
    Image.new("RGB", size, "#903030").save(data, fmt, **options)
    return data.getvalue()


class AlbumTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.app = create_app(self.directory)
        self.app.testing = True
        self.client = self.app.test_client()

    def join(self, name="Léa", client=None):
        client = client or self.client
        path = self.directory / "invite"
        client.post(
            "/api/invite", json={"token": path.read_text()}, headers={"X-Album": "1"}
        )
        return client.post(
            "/api/guest", json={"nickname": name}, headers={"X-Album": "1"}
        )

    def upload(self, data, key=None, challenge=""):
        return self.client.post(
            "/api/photos",
            data=data,
            content_type="image/jpeg",
            headers={
                "X-Album": "1",
                "X-Upload-Id": key or uuid4().hex,
                "X-Challenge": challenge,
            },
        )

    def test_challenges_are_optional_shared_and_persistent(self):
        path = self.directory / "custom.json"
        path.write_text('{"dance":"La danse","toast":"Un toast"}')
        self.client = create_app(self.directory, challenge_file=path).test_client()
        self.join()
        data = photo()
        self.assertEqual(self.upload(data, challenge="unknown").status_code, 400)
        self.assertEqual(self.upload(data, challenge="dance").status_code, 204)
        self.assertEqual(self.upload(data).status_code, 204)
        page = self.client.get("/api/photos").json
        self.assertEqual([x["challenge_id"] for x in page["items"]], [None, "dance"])
        self.assertEqual([x["done"] for x in page["challenges"]], [True, False])
        path.write_text('{"dance":"Sur la piste"}')
        other = create_app(self.directory, challenge_file=path).test_client()
        self.join("Lou", other)
        self.assertTrue(other.get("/api/photos?after=2").json["challenges"][0]["done"])
        self.assertEqual(
            other.get("/api/photos").json["items"][1]["challenge_label"], "Sur la piste"
        )
        path.write_text("{}")
        other = create_app(self.directory, challenge_file=path).test_client()
        self.join("Lou", other)
        page = other.get("/api/photos").json
        self.assertEqual(page["challenges"], [])
        self.assertEqual(page["items"][1]["challenge_label"], "La danse")

    def test_challenge_config_validation(self):
        path = self.directory / "custom.json"
        for value in (
            "[]",
            '{"foo":""}',
            '{"a":"X","a":"Y"}',
            '{"*":12}',
            '{"x":false}',
        ):
            path.write_text(value)
            with self.assertRaises((ValueError, TypeError)):
                load_challenges(path)

    def test_migration_from_v1_preserves_photo(self):
        old = self.directory / "old"
        old.mkdir()
        data = photo()
        db = sqlite3.connect(old / "album.sqlite")
        db.executescript((BASE / "schema.sql").read_text())
        db.execute("INSERT INTO photos VALUES(1,'id','Léa',1,?,?)", (data, data))
        db.commit()
        db.close()
        guest = create_app(old).test_client()
        guest.post(
            "/api/invite",
            json={"token": (old / "invite").read_text()},
            headers={"X-Album": "1"},
        )
        guest.post("/api/guest", json={"nickname": "Lou"}, headers={"X-Album": "1"})
        self.assertIsNone(guest.get("/api/photos").json["items"][0]["challenge_id"])
        self.assertEqual(guest.get("/api/photos/1/full").data, data)

    def test_container_requires_an_invitation_even_on_loopback(self):
        guest = create_app(self.directory).test_client()
        self.assertEqual(guest.get("/health").status_code, 204)
        self.assertEqual(guest.get("/invitation.png").status_code, 403)
        self.assertEqual(
            guest.post(
                "/api/guest", json={"nickname": "Lou"}, headers={"X-Album": "1"}
            ).status_code,
            403,
        )

    def test_external_invitation(self):
        origin = "https://album.example.org"
        client = create_app(self.directory, origin).test_client()
        args = {"base_url": origin, "headers": {"X-Album": "1"}}
        self.assertEqual(client.get("/invitation.png", **args).status_code, 403)
        self.assertEqual(
            client.post("/api/guest", json={"nickname": "A"}, **args).status_code, 403
        )
        self.assertEqual(
            client.post("/api/invite", json={"token": "bad"}, **args).status_code, 403
        )
        with Image.open(self.directory / "invitation.png") as image:
            link = urlsplit(zxingcpp.read_barcode(image.convert("RGB")).text)
        self.assertEqual(link._replace(fragment="").geturl(), origin + "/")
        self.assertTrue(link.fragment)
        result = client.post("/api/invite", json={"token": link.fragment}, **args)
        self.assertEqual(result.status_code, 204)
        self.assertIn("Secure", result.headers["Set-Cookie"])
        self.assertEqual(client.get("/api/photos", **args).status_code, 401)
        self.assertEqual(
            client.post("/api/guest", json={"nickname": "A"}, **args).status_code, 200
        )
        self.assertEqual(client.get("/api/photos", **args).json["items"], [])
        self.assertEqual(client.get("/invitation.png", **args).status_code, 403)

    def test_only_configured_host_is_trusted(self):
        origin = "http://192.168.1.10:8766"
        client = create_app(self.directory, origin).test_client()
        self.assertEqual(
            client.get("/invitation.png", base_url=origin).status_code, 403
        )
        for host in ("http://localhost", "http://unknown.example"):
            self.assertEqual(client.get("/", base_url=host).status_code, 400)

    def test_protected_routes_and_validation(self):
        self.assertEqual(self.client.get("/api/photos").status_code, 401)
        self.assertEqual(self.client.get("/api/photos/1/full").status_code, 401)
        self.assertEqual(self.upload(photo()).status_code, 401)
        self.assertEqual(
            self.client.post("/api/guest", json={"nickname": "A"}).status_code, 403
        )
        for name in ("   ", "a" * 33, None, "a\x00b", []):
            self.assertEqual(self.join(name).status_code, 400)
        self.assertEqual(self.join("  Léa  ").json["nickname"], "Léa")
        self.assertEqual(self.upload(b"fake").status_code, 415)
        self.assertEqual(self.upload(photo("GIF")).status_code, 415)
        self.assertEqual(self.upload(photo(), "abc").status_code, 400)
        with patch("photos.MAX_PIXELS", 100):
            self.assertEqual(self.upload(photo()).status_code, 415)
        self.app.config["MAX_CONTENT_LENGTH"] = 300
        self.assertEqual(self.upload(photo()).status_code, 413)
        self.assertEqual(self.client.get("/api/photos").json["items"], [])

    def test_shared_album_retries_metadata_and_restart(self):
        exif = Image.Exif()
        exif[274] = 6
        exif[315] = "Private"
        data = photo(size=(1000, 700), exif=exif)
        self.join()
        key = uuid4().hex
        for _ in range(2):
            self.assertEqual(self.upload(data, key).status_code, 204)
        self.join("Marie")
        self.assertEqual(self.upload(photo()).status_code, 204)
        guest = create_app(self.directory).test_client()
        self.join("Louis", guest)
        items = guest.get("/api/photos").json["items"]
        self.assertEqual([x["nickname"] for x in items], ["Marie", "Léa"])
        for kind, size in (("full", (700, 1000)), ("thumb", (420, 600))):
            response = guest.get(f"/api/photos/1/{kind}")
            self.assertEqual(response.mimetype, "image/jpeg")
            with Image.open(io.BytesIO(response.data)) as image:
                self.assertEqual(image.size, size)
                self.assertFalse(image.getexif())

    def test_concurrent_retries_advance_the_album_once(self):
        self.join()
        headers = {"X-Album": "1", "X-Upload-Id": uuid4().hex}
        cookie = self.client.get_cookie("wedding_session").value
        barrier = Barrier(2, timeout=5)
        data = photo()

        def convert(stream):
            barrier.wait()
            return data, data

        def send():
            client = self.app.test_client()
            client.set_cookie("wedding_session", cookie)
            return client.post("/api/photos", data=data, headers=headers).status_code

        with patch("app.prepare", side_effect=convert), ThreadPoolExecutor(2) as pool:
            requests = [pool.submit(send) for _ in range(2)]
            self.assertEqual([r.result() for r in requests], [204, 204])
        self.assertEqual(self.upload(data).status_code, 204)
        page = self.client.get("/api/photos").json
        self.assertEqual([row["id"] for row in page["items"]], [2, 1])

    def test_poll_skips_unchanged_data_and_refreshes_after_restart(self):
        self.join()
        page = self.client.get("/api/photos").json
        query = "/api/photos?after=0&version=" + page["version"]
        self.assertEqual(self.client.get(query).status_code, 204)
        self.assertEqual(self.app.test_client().get(query).status_code, 401)
        self.assertEqual(self.upload(photo()).status_code, 204)
        latest = self.client.get(query).json
        self.assertEqual(latest["items"][0]["id"], 1)
        query = "/api/photos?after=1&version=" + latest["version"]
        self.assertEqual(self.client.get(query).status_code, 204)
        config = self.directory / "updated.json"
        config.write_text('{"toast":"Un toast"}')
        restarted = create_app(self.directory, challenge_file=config).test_client()
        self.join(client=restarted)
        self.assertEqual(restarted.get(query).json["challenges"][0]["id"], "toast")

    def test_phone_formats(self):
        self.join()
        for fmt in ("PNG", "WEBP", "HEIF", "AVIF"):
            with self.subTest(fmt=fmt):
                self.assertEqual(self.upload(photo(fmt)).status_code, 204)

    def test_cursors(self):
        self.join()
        data = photo()
        for _ in range(PAGE + 2):
            self.assertEqual(self.upload(data).status_code, 204)
        first = self.client.get("/api/photos").json
        self.assertTrue(first["more"])
        self.assertEqual(len(first["items"]), PAGE)
        older = self.client.get("/api/photos?before=3").json
        self.assertEqual([p["id"] for p in older["items"]], [2, 1])
        fresh = self.client.get("/api/photos?after=1").json
        self.assertTrue(fresh["more"])
        self.assertEqual(fresh["items"][0]["id"], 2)
        remaining = self.client.get(
            f"/api/photos?after={fresh['items'][-1]['id']}&version={fresh['version']}"
        ).json
        self.assertEqual([row["id"] for row in remaining["items"]], [PAGE + 2])
        for query in (
            "before=-1",
            "after=NaN",
            "before=1&after=2",
            "after=99999999999999999999",
        ):
            self.assertEqual(self.client.get("/api/photos?" + query).status_code, 400)

    @patch("app.time.monotonic", return_value=42)
    def test_upload_throttle_and_window_reset(self, clock):
        self.join()
        data = photo()
        key = uuid4().hex
        for _ in range(60):
            self.assertEqual(self.upload(data, key).status_code, 204)
        self.assertEqual(self.upload(data, key).status_code, 429)
        clock.return_value = 60
        self.assertEqual(self.upload(data, key).status_code, 204)
