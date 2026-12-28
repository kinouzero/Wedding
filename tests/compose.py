"""Run an isolated Compose acceptance test on loopback port 8766."""

import http.cookiejar
import io
import json
import os
import secrets
import subprocess
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import uuid4
from zipfile import ZipFile

import zxingcpp
from PIL import Image


class ContainerTest(unittest.TestCase):
    def test_persistent_album(self):
        origin = "http://127.0.0.1:8766"
        project = "wedding-test-" + uuid4().hex[:12]
        env = dict(
            os.environ,
            ADMIN_PASSWORD=secrets.token_urlsafe(20),
            ALBUM_URL=origin,
            BIND_ADDRESS="127.0.0.1",
            FIRST_NAME="June",
            SECOND_NAME="Alex",
            WEDDING_DATE="23 mai 2027",
        )

        def compose(*args):
            subprocess.run(
                [
                    "docker",
                    "compose",
                    "-f",
                    "compose.yaml",
                    "--env-file",
                    os.devnull,
                    "-p",
                    project,
                    *args,
                ],
                env=env,
                check=True,
            )

        self.addCleanup(compose, "down", "--volumes", "--timeout", "2")
        compose("up", "--wait", "--wait-timeout", "60")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "code.png"
            compose("cp", "wedding:/app/instance/invitation.png", str(path))
            qr = path.read_bytes()
            with Image.open(path) as image:
                link = urlsplit(zxingcpp.read_barcode(image.convert("RGB")).text)
        self.assertEqual(link._replace(fragment="").geturl(), origin + "/")
        browser = build_opener(
            ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

        def fetch(path, data=None, **headers):
            if isinstance(data, dict):
                data = json.dumps(data).encode()
                headers["Content-Type"] = "application/json"
            req = Request(origin + path, data=data, headers={"X-Album": "1", **headers})
            with browser.open(req, timeout=10) as response:
                return response.read()

        home = fetch("/").decode()
        for value in ("June", "Alex", "23 mai 2027"):
            self.assertIn(value, home)
        fetch("/api/invite", {"token": link.fragment})
        fetch("/api/guest", {"nickname": "Lou"})
        # Exercise a multi-chunk full-size response through Waitress.
        sample = io.BytesIO()
        Image.effect_noise((4032, 256), 80).save(sample, "PNG")
        fetch(
            "/api/photos",
            sample.getvalue(),
            **{"X-Upload-Id": uuid4().hex, "Content-Type": "image/jpeg"},
        )
        compose(
            "up", "--force-recreate", "--wait", "--wait-timeout", "60", "--timeout", "2"
        )
        fetch("/admin/login", {"password": env["ADMIN_PASSWORD"]})
        self.assertEqual(fetch("/invitation.png"), qr)
        self.assertEqual(json.loads(fetch("/admin/photos"))["total"], 1)
        self.assertIn(b'id="registered">1<', fetch("/admin/dashboard"))
        archive = fetch("/admin/album.zip")
        self.assertEqual(fetch("/admin/album.zip", Range="bytes=100-"), archive[100:])
        with ZipFile(io.BytesIO(archive)) as bundle:
            full = bundle.read("photo-000001.jpg")
        self.assertGreater(len(full), 512 * 1024)
        self.assertEqual(full, fetch("/api/photos/1/full"))
        self.assertEqual(full, fetch("/admin/photos/1/full"))
        with Image.open(io.BytesIO(full)) as stored:
            self.assertEqual((stored.format, stored.size), ("JPEG", (4032, 256)))
        self.assertEqual(
            json.loads(fetch("/api/photos"))["items"][0]["nickname"], "Lou"
        )


if __name__ == "__main__":
    unittest.main()
