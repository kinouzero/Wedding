"""Printable QR codes for a single invitation URL."""

import io
import math
import random

import segno
from PIL import Image


def heart_image(url):
    # Extend the module grid into two circular lobes and a tapered point.
    # Preserve the entire encoded square and separate it from the pattern.
    matrix = segno.make_qr(url, error="m").matrix
    size = len(matrix)
    radius = size * 0.625
    offset = size * 0.56
    center_y = size * 0.217
    tip = center_y + offset + math.sqrt(2) * radius
    width = 2 * math.ceil(radius + offset) + 5
    height = math.ceil(tip + radius - center_y) + 5
    left = (width - size) // 2
    top = round((height - tip - center_y + radius) / 2)
    image = Image.new("RGB", (width, height), "white")
    ink = (28, 72, 57)
    # A fixed decorative pattern keeps repeated downloads identical.
    pattern = random.Random(27)
    for y in range(height):
        row = y - top
        dy = row + 0.5 - center_y
        for x in range(width):
            col = x - left
            if 0 <= row < size and 0 <= col < size:
                dark = matrix[row][col]
            elif -1 <= row <= size and -1 <= col <= size:
                continue
            else:
                dx = abs(x - width // 2)
                if dy <= radius / math.sqrt(2):
                    inset = radius - math.hypot(dx - offset, dy)
                else:
                    inset = (tip - row - 0.5 - dx) / math.sqrt(2)
                if inset < 0:
                    continue
                dark = inset < 1 or pattern.random() < 0.48
            if dark:
                image.putpixel((x, y), ink)
    return image.resize((width * 16, height * 16), Image.Resampling.NEAREST)


def invitation_png(url):
    output = io.BytesIO()
    heart_image(url).save(output, "PNG")
    return output.getvalue()
