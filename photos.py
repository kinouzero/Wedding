import io
import shutil
import subprocess
import threading

from PIL import Image, ImageCms, ImageOps
from pillow_heif import register_heif_opener
from werkzeug.exceptions import ServiceUnavailable, UnsupportedMediaType

register_heif_opener()
MAX_PIXELS = 52_000_000
MAX_BYTES = 20 * 1024**2
FORMATS = ("JPEG", "PNG", "WEBP", "HEIF", "AVIF")
# Bound peak memory independently from the number of HTTP threads.
slots = threading.BoundedSemaphore(2)
JPEGTRAN = shutil.which("jpegtran")
SRGB = ImageCms.createProfile("sRGB")
TRANSFORMS = {
    2: ("-flip", "horizontal"),
    3: ("-rotate", "180"),
    4: ("-flip", "vertical"),
    5: ("-transpose",),
    6: ("-rotate", "90"),
    7: ("-transverse",),
    8: ("-rotate", "270"),
}


def jpeg(image, quality, **options):
    output = io.BytesIO()
    image.save(output, "JPEG", quality=quality, **options)
    return output.getvalue()


def lossless_jpeg(stream, orientation):
    # Rebuild the JPEG without private markers or trailing bytes. Never trim
    # edge blocks when the requested rotation cannot be lossless.
    stream.seek(0)
    try:
        result = subprocess.run(
            [
                JPEGTRAN,
                "-strict",
                "-copy",
                "none",
                "-optimize",
                "-perfect",
                "-maxscans",
                "100",
                "-maxmemory",
                "384000",
                *TRANSFORMS.get(orientation, ()),
            ],
            input=stream.read(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ServiceUnavailable() from error
    return result.stdout if result.returncode == 0 else None


def normalize(image):
    ImageOps.exif_transpose(image, in_place=True)
    profile = image.info.get("icc_profile")
    if image.mode.startswith("I;16"):
        # A PNG transparency key identifies one exact sample before quantization.
        transparent = image.info.pop("transparency", None)
        levels = [255 if v == transparent else v // 257 for v in range(65536)]
        image = image.convert("I").point(levels, "L")
    elif image.has_transparency_data:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", image.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    if image.mode not in ("RGB", "CMYK", "L"):
        image = image.convert("RGB")
    if profile:
        try:
            icc = ImageCms.ImageCmsProfile(io.BytesIO(profile))
            image = ImageCms.profileToProfile(image, icc, SRGB, outputMode="RGB")
        except (ImageCms.PyCMSError, OSError, ValueError):
            # Use decoded channels if the embedded profile is invalid.
            pass
    if image.mode != "RGB":
        image = image.convert("RGB")
    image.info.clear()
    return image


def thumbnail(image):
    image.thumbnail((600, 600), Image.Resampling.LANCZOS)
    if image.mode == "L":
        image = image.convert("RGB")
    return jpeg(image, 83)


def prepare(stream):
    if not slots.acquire(timeout=8):
        raise ServiceUnavailable()
    try:
        with Image.open(stream, formats=FORMATS) as source:
            if (
                source.width * source.height > MAX_PIXELS
                or max(source.size) > 65500
                or getattr(source, "is_animated", False)
            ):
                raise UnsupportedMediaType()
            if (
                JPEGTRAN
                and source.format == "JPEG"
                and source.mode in ("RGB", "L")
                and not source.info.get("icc_profile")
            ):
                full = lossless_jpeg(stream, source.getexif().get(274, 1))
                if full:
                    # Let Pillow decode the oriented JPEG at thumbnail resolution.
                    with Image.open(io.BytesIO(full), formats=("JPEG",)) as preview:
                        return full, thumbnail(preview)
            image = normalize(source)
            full = jpeg(image, 95, subsampling=0, optimize=True)
            return full, thumbnail(image)
    except (
        OSError,
        ValueError,
        SyntaxError,
        EOFError,
        Image.DecompressionBombError,
    ) as error:
        raise UnsupportedMediaType() from error
    finally:
        slots.release()
