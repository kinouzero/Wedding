import io
import unittest
from unittest.mock import patch

from PIL import Image, ImageCms, JpegImagePlugin
from werkzeug.exceptions import UnsupportedMediaType

from photos import JPEGTRAN, prepare


def encode(image, fmt, **options):
    output = io.BytesIO()
    image.save(output, fmt, **options)
    return output.getvalue()


class ConversionTests(unittest.TestCase):
    def test_full_size_and_color_detail_across_formats(self):
        image = Image.new("RGB", (4032, 256))
        image.putdata([(224, 32, 40), (30, 28, 220)] * (4032 * 128))
        for fmt in ("PNG", "WEBP", "HEIF", "AVIF"):
            with self.subTest(fmt=fmt):
                data = encode(image, fmt)
                full, thumb = prepare(io.BytesIO(data))
                with (
                    Image.open(io.BytesIO(full)) as stored,
                    Image.open(io.BytesIO(thumb)) as preview,
                ):
                    self.assertEqual((stored.format, stored.size), ("JPEG", image.size))
                    self.assertEqual(JpegImagePlugin.get_sampling(stored), 0)
                    self.assertEqual((preview.format, max(preview.size)), ("JPEG", 600))
                    if fmt == "PNG":
                        for x in (100, 101):
                            wanted = image.getpixel((x, 100))
                            actual = stored.getpixel((x, 100))
                            self.assertLess(
                                max(
                                    abs(a - b)
                                    for a, b in zip(wanted, actual, strict=True)
                                ),
                                10,
                            )

    @unittest.skipUnless(JPEGTRAN, "Install libjpeg-turbo tools for the lossless path")
    def test_jpeg_keeps_decoded_pixels_but_strips_metadata_and_trailing_data(self):
        image = Image.effect_noise((4016, 80), 48).convert("RGB")
        exif = Image.Exif()
        exif[315] = "Private"
        data = (
            encode(image, "JPEG", quality=78, exif=exif, comment=b"Private")
            + b"Private"
        )
        full, thumb = prepare(io.BytesIO(data))
        with (
            Image.open(io.BytesIO(data)) as original,
            Image.open(io.BytesIO(full)) as stored,
        ):
            self.assertEqual(original.tobytes(), stored.tobytes())
            self.assertFalse(stored.getexif())
        for part in (full, thumb):
            self.assertNotIn(b"Private", part)

    def test_rotation_never_crops_edges_even_without_jpegtran(self):
        exif = Image.Exif()
        exif[274] = 6
        for width, height in [(4016, 64), (4031, 67)]:
            image = Image.new("RGB", (width, height), "black")
            image.paste("white", (0, 0, width // 2, height))
            for tool in (None, JPEGTRAN):
                with (
                    self.subTest(height=height, tool=tool),
                    patch("photos.JPEGTRAN", tool),
                ):
                    full, _ = prepare(io.BytesIO(encode(image, "JPEG", exif=exif)))
                    with Image.open(io.BytesIO(full)) as stored:
                        self.assertEqual(stored.size, (height, width))
                        self.assertGreater(min(stored.getpixel((12, 10))), 245)
                        self.assertLess(max(stored.getpixel((12, width - 10))), 10)
                        self.assertFalse(stored.getexif())

    def test_jpeg_thumbnail_matches_full_orientation_and_excludes_metadata(self):
        image = Image.new("L", (3200, 2400), 0)
        image.paste(255, (0, 0, 1600, 2400))
        exif = Image.Exif()
        exif[274] = 6
        exif[315] = "Private"
        data = encode(image, "JPEG", exif=exif)
        full, thumbnail = prepare(io.BytesIO(data))
        for file, size in ((full, (2400, 3200)), (thumbnail, (450, 600))):
            with Image.open(io.BytesIO(file)) as result:
                self.assertEqual(result.size, size)
                self.assertFalse(result.getexif())
                self.assertNotIn(b"Private", file)
                gray = result.convert("L")
                self.assertGreater(gray.getpixel((20, 20)), 245)
                self.assertLess(gray.getpixel((20, size[1] - 20)), 10)

    def test_reject_truncated_jpeg(self):
        data = encode(Image.new("RGB", (256, 256), "red"), "JPEG")
        with self.assertRaises(UnsupportedMediaType):
            prepare(io.BytesIO(data[:-16]))

    def test_transparency_and_16_bit_grayscale(self):
        for image, expected in [
            (Image.new("RGBA", (64, 64), (0, 0, 0, 0)), 255),
            (Image.new("RGBA", (64, 64), (0, 0, 0, 128)), 127),
            (Image.new("I;16", (64, 64), 32768), 128),
        ]:
            with self.subTest(mode=image.mode, expected=expected):
                full, _ = prepare(io.BytesIO(encode(image, "PNG")))
                with Image.open(io.BytesIO(full)) as stored:
                    self.assertAlmostEqual(
                        stored.getpixel((16, 16))[0], expected, delta=2
                    )

    def test_color_profile_is_processed_without_copying_private_metadata(self):
        image = Image.new("RGB", (60, 20), "red")
        for profile in (
            ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes(),
            b"invalid",
        ):
            full, _ = prepare(io.BytesIO(encode(image, "PNG", icc_profile=profile)))
            with Image.open(io.BytesIO(full)) as stored:
                self.assertGreater(stored.getpixel((10, 10))[0], 245)
                self.assertNotIn("icc_profile", stored.info)

    def test_16_bit_png_transparency_applies_only_to_the_exact_sample(self):
        image = Image.new("I;16", (64, 64), 32768)
        image.paste(Image.new("I;16", (32, 64), 32769), (32, 0))
        data = encode(image, "PNG", transparency=32768)
        for file in prepare(io.BytesIO(data)):
            with Image.open(io.BytesIO(file)) as result:
                self.assertGreater(min(result.getpixel((16, 16))), 250)
                self.assertAlmostEqual(result.getpixel((48, 16))[0], 127, delta=2)

    def test_refuse_dimensions_that_jpeg_cannot_store(self):
        with self.assertRaises(UnsupportedMediaType):
            prepare(io.BytesIO(encode(Image.new("L", (66000, 1)), "PNG")))
