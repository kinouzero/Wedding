import io
import unittest

import zxingcpp
from PIL import Image, ImageChops

from invitations import invitation_png


class HeartInvitationTests(unittest.TestCase):
    def test_heart_outline_and_readable_invitation(self):
        for origin in ("http://192.168.1.25:8766", "https://memories.example"):
            url = f"{origin}/#test-invitation-{'a' * 27}"
            with (
                self.subTest(origin=origin),
                Image.open(io.BytesIO(invitation_png(url))) as image,
            ):
                ink = ImageChops.invert(image.convert("L"))
                mask = ink.crop(ink.getbbox()).resize(
                    (100, 100), Image.Resampling.NEAREST
                )
                # Two separate lobes at the top and one centered tip.
                self.assertIsNotNone(mask.crop((10, 0, 40, 10)).getbbox())
                self.assertIsNotNone(mask.crop((60, 0, 90, 10)).getbbox())
                self.assertIsNone(mask.crop((47, 0, 53, 7)).getbbox())
                self.assertIsNotNone(mask.crop((45, 94, 55, 100)).getbbox())
                self.assertIsNone(mask.crop((0, 80, 25, 100)).getbbox())
                self.assertIsNone(mask.crop((75, 80, 100, 100)).getbbox())

                for width in (240, 340):
                    small = image.copy()
                    small.thumbnail((width, width))
                    decoded = zxingcpp.read_barcode(small)
                    self.assertIsNotNone(decoded)
                    self.assertEqual(decoded.text, url)
