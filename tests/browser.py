"""Run from the project root using python -m tests.browser."""

import io
import os
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from zipfile import ZipFile

import zxingcpp
from PIL import Image
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import WSGIRequestHandler, make_server

from app import create_app
from tests.test_album import photo


class QuietHandler(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


class BrowserTest(unittest.TestCase):
    def test_guest_flow(self):
        with tempfile.TemporaryDirectory() as temp, sync_playwright() as pw:
            directory = Path(temp)
            config = directory / "challenges.json"
            config.write_text('{"toast":"Un toast","dance":"La danse"}')
            password = secrets.token_urlsafe(16)
            with patch.dict(os.environ, ADMIN_PASSWORD=password):
                app = create_app(
                    directory, "http://127.0.0.1:8766", challenge_file=config
                )

            server = make_server(
                "127.0.0.1", 0, app, threaded=True, request_handler=QuietHandler
            )
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            url = f"http://127.0.0.1:{server.server_port}/"
            with Image.open(directory / "invitation.png") as image:
                token = urlsplit(
                    zxingcpp.read_barcode(image.convert("RGB")).text
                ).fragment
            errors = []
            chromium = pw.chromium.launch()
            webkit = pw.webkit.launch()
            try:
                phone = webkit.new_page(
                    viewport={"width": 390, "height": 844},
                    is_mobile=True,
                    has_touch=True,
                )
                laptop = chromium.new_page()
                for page, name in ((phone, "Léa"), (laptop, "Max")):
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(url)
                    expect(page.locator("#login")).to_be_hidden()
                    page.goto(url + "#" + token)
                    page.locator("#nickname").fill(name)
                    page.locator("form button").click()
                    expect(page.locator("#empty")).to_be_visible()
                    self.assertTrue(
                        page.evaluate(
                            "document.documentElement.scrollWidth <= innerWidth"
                        )
                    )
                phone.reload()
                expect(phone.locator("#profile span")).to_have_text("Léa")
                expect(
                    phone.get_by_role("button", name="Afficher le QR code")
                ).to_have_count(0)
                self.assertEqual(phone.request.get(url + "invitation.png").status, 403)
                sample = directory / "sample.jpg"
                sample.write_bytes(photo())
                # The guest can pick a file while the first gallery request is pending.
                pending = []
                laptop.route(
                    "**/api/photos", lambda route: pending.append(route), times=1
                )
                laptop.reload()
                laptop.locator("#files").set_input_files(sample)
                expect(laptop.locator("#selection select")).to_be_hidden()
                pending.pop().continue_()
                expect(laptop.locator("#selection select")).to_be_visible()
                expect(laptop.locator("#selection option")).to_have_text(
                    ["Sans défi", "1. Un toast", "2. La danse"]
                )
                laptop.route(
                    "**/api/photos", lambda route: route.fulfill(status=410), times=1
                )
                laptop.locator("#send").click()
                expect(laptop.locator("#selection")).to_contain_text(
                    "supprimée par l’administration"
                )
                expect(laptop.locator("#send")).to_be_disabled()
                laptop.locator("#transfer .close").click()
                expect(phone.locator("#score")).to_have_text("0 / 2")
                phone.locator("#files").set_input_files([sample, sample])
                selects = phone.locator("#selection select")
                expect(selects.first.locator("option")).to_have_text(
                    ["Sans défi", "1. Un toast", "2. La danse"]
                )
                expect(selects.first).to_have_value("")
                selects.first.select_option("toast")
                expect(selects.last).to_have_value("")
                phone.locator("#send").click()
                expect(laptop.locator("#grid button")).to_have_count(2, timeout=12000)
                expect(laptop.locator("#score")).to_have_text("1 / 2")
                expect(laptop.locator("#grid button").first).to_have_text("Léa")
                expect(laptop.locator("#grid button").last).to_contain_text("Un toast")
                laptop.locator("#grid button").first.click()
                expect(laptop.locator("#byline")).to_contain_text("Léa")
                laptop.keyboard.press("ArrowRight")
                expect(laptop.locator("#download")).to_have_attribute(
                    "download", "mariage-1.jpg"
                )
                expect(laptop.locator("#byline")).to_contain_text("Un toast")
                laptop.keyboard.press("Escape")
                laptop.locator("#files").set_input_files(
                    {"name": "bad.jpg", "mimeType": "image/jpeg", "buffer": b"invalid"}
                )
                laptop.locator("#send").click()
                expect(laptop.locator("#selection")).to_contain_text(
                    "non prise en charge"
                )
                laptop.locator("#transfer .close").click()
                with laptop.expect_file_chooser() as picker:
                    laptop.locator("#checklist button").last.click()
                picker.value.set_files(sample)
                expect(laptop.locator("#selection select")).to_have_value("dance")
                laptop.locator("#send").click()
                expect(phone.locator("#score")).to_have_text("2 / 2", timeout=12000)
                expect(phone.locator("#grid button").first).to_contain_text(
                    "Max", timeout=12000
                )
                manager = chromium.new_page(viewport={"width": 390, "height": 844})
                manager.on("pageerror", lambda error: errors.append(str(error)))
                manager.goto(url)
                manager.get_by_role("link", name="Administration").click()
                manager.locator("#password").fill(password)
                manager.locator("#authenticate button").click()
                expect(manager).to_have_url(url + "admin/dashboard")
                expect(manager.locator("#registered")).to_have_text("2")
                expect(manager.locator("#photo-total")).to_have_text("3")
                expect(manager.locator("#untagged")).to_have_text("1")
                expect(manager.locator("#completed")).to_have_text("2 / 2")
                expect(manager.locator("tbody tr").first).to_contain_text("Léa")
                expect(manager.locator("tbody tr").first.locator("td")).to_have_text(
                    ["2", "1"]
                )
                expect(manager.locator(".challenge-stats li")).to_have_count(2)
                self.assertTrue(
                    manager.evaluate(
                        "document.documentElement.scrollWidth <= innerWidth"
                    )
                )
                manager.get_by_role("link", name="QR code").click()
                expect(manager.locator("#print")).to_be_enabled()
                manager.evaluate("window.print = () => window.printRequested = true")
                manager.locator("#print").click()
                self.assertTrue(manager.evaluate("window.printRequested"))
                expect(
                    manager.get_by_role("navigation", name="Motif du QR code")
                ).to_have_count(0)
                expect(manager.locator("#code")).to_have_attribute(
                    "src", "/invitation.png"
                )
                with manager.expect_download() as download:
                    manager.get_by_role("link", name="Télécharger le QR code").click()
                self.assertEqual(
                    download.value.suggested_filename, "memories-heart.png"
                )
                with Image.open(download.value.path()) as png:
                    code = zxingcpp.read_barcode(png.convert("RGB"))
                    self.assertTrue(code and urlsplit(code.text).fragment == token)
                for medium in ("screen", "print"):
                    manager.emulate_media(media=medium)
                    if medium == "print":
                        for selector in ("header", ".invite-tools"):
                            expect(manager.locator(selector)).to_be_hidden()
                    with Image.open(
                        io.BytesIO(manager.locator("#code").screenshot())
                    ) as displayed:
                        decoded = zxingcpp.read_barcode(displayed.convert("RGB"))
                        self.assertTrue(
                            decoded and urlsplit(decoded.text).fragment == token,
                            medium,
                        )
                manager.emulate_media(media="screen")
                manager.get_by_role("link", name="Photos", exact=True).click()
                cards = manager.locator("#library article")
                expect(cards).to_have_count(3)
                self.assertTrue(
                    manager.evaluate(
                        "document.documentElement.scrollWidth <= innerWidth"
                    )
                )
                manager.route(
                    "**/admin/export", lambda route: route.fulfill(status=409), times=1
                )
                manager.locator("#download").click()
                expect(manager.locator("#message")).to_contain_text("déjà en cours")
                with manager.expect_download() as downloading:
                    manager.locator("#download").click()
                with ZipFile(downloading.value.path()) as archive:
                    self.assertEqual(len(archive.namelist()), 3)
                cards.first.locator(".trash").click()
                manager.locator("#cancel").click()
                expect(cards).to_have_count(3)
                cards.first.locator(".trash").click()
                # Deletion succeeds, but the next list request fails.
                manager.route("**/admin/photos", lambda route: route.abort(), times=1)
                manager.locator("#commit").click()
                expect(manager.locator("#message")).to_contain_text("Actualisez")
                expect(cards).to_have_count(0)
                expect(manager.locator("#selectAll")).to_be_hidden()
                manager.locator("#refresh").click()
                expect(cards).to_have_count(2)
                expect(phone.locator("#score")).to_have_text("1 / 2", timeout=12000)
                manager.locator("#selectAll").click()
                manager.locator("#remove").click()
                manager.locator("#commit").click()
                expect(cards).to_have_count(0)
                expect(laptop.locator("#empty")).to_be_visible(timeout=12000)
                manager.get_by_role("link", name="Tableau de bord").click()
                expect(manager.locator("#registered")).to_have_text("2")
                expect(manager.locator("#photo-total")).to_have_text("0")
                expect(manager.locator("#completed")).to_have_text("0 / 2")
                manager.locator("#logout").click()
                expect(manager.locator("#password")).to_be_visible()
                self.assertEqual(errors, [])
            finally:
                webkit.close()
                chromium.close()


if __name__ == "__main__":
    unittest.main()
