"""A picture of a short code, drawn with the standard library because Doppler ships no image library."""

import math
import random
import secrets
import struct
import zlib

WIDTH, HEIGHT = 360, 120
LENGTH = 5
STROKE = 3.6
BACKGROUND = (0x2B, 0x2D, 0x31)
COLOURS = ((255, 214, 102), (126, 231, 135), (121, 192, 255), (255, 166, 196), (214, 188, 250), (255, 180, 120))

# Letters as lines on a grid 4 wide and 6 high, from the top left. Characters
# that look alike when bent, such as O and 0 or I and 1, are left out.
LETTERS = {
    "A": [[(0, 6), (2, 0), (4, 6)], [(0.8, 4), (3.2, 4)]],
    "C": [[(4, 1), (3, 0), (1, 0), (0, 1.2), (0, 4.8), (1, 6), (3, 6), (4, 5)]],
    "E": [[(4, 0), (0, 0), (0, 6), (4, 6)], [(0, 3), (3, 3)]],
    "F": [[(4, 0), (0, 0), (0, 6)], [(0, 3), (3, 3)]],
    "H": [[(0, 0), (0, 6)], [(4, 0), (4, 6)], [(0, 3), (4, 3)]],
    "K": [[(0, 0), (0, 6)], [(4, 0), (0, 3.4)], [(1.3, 2.5), (4, 6)]],
    "L": [[(0, 0), (0, 6), (4, 6)]],
    "M": [[(0, 6), (0, 0), (2, 3.2), (4, 0), (4, 6)]],
    "N": [[(0, 6), (0, 0), (4, 6), (4, 0)]],
    "P": [[(0, 6), (0, 0), (3, 0), (4, 0.9), (4, 2.3), (3, 3.2), (0, 3.2)]],
    "R": [[(0, 6), (0, 0), (3, 0), (4, 0.9), (4, 2.1), (3, 3), (0, 3)], [(1.8, 3), (4, 6)]],
    "T": [[(0, 0), (4, 0)], [(2, 0), (2, 6)]],
    "W": [[(0, 0), (1, 6), (2, 2.6), (3, 6), (4, 0)]],
    "X": [[(0, 0), (4, 6)], [(4, 0), (0, 6)]],
    "Y": [[(0, 0), (2, 3), (4, 0)], [(2, 3), (2, 6)]],
    "3": [[(0, 0.8), (1, 0), (3, 0), (4, 0.9), (4, 2.1), (3, 3), (1.6, 3)],
          [(3, 3), (4, 3.9), (4, 5.1), (3, 6), (1, 6), (0, 5.2)]],
    "4": [[(3, 6), (3, 0), (0, 4), (4, 4)]],
    "7": [[(0, 0), (4, 0), (1.5, 6)]],
}


def new_code() -> str:
    return "".join(secrets.choice(tuple(LETTERS)) for _ in range(LENGTH))


def normalise(text: str) -> str:
    return "".join(text.split()).upper()


def _line(pixels: bytearray, start, end, radius: float, colour):
    """A line with round ends and smooth edges."""
    (x0, y0), (x1, y1) = start, end
    dx, dy = x1 - x0, y1 - y0
    long = dx * dx + dy * dy or 1e-9
    reach = radius + 1
    for y in range(max(0, int(min(y0, y1) - reach)), min(HEIGHT, int(max(y0, y1) + reach) + 1)):
        for x in range(max(0, int(min(x0, x1) - reach)), min(WIDTH, int(max(x0, x1) + reach) + 1)):
            along = min(1.0, max(0.0, ((x - x0) * dx + (y - y0) * dy) / long))
            cover = radius + 0.5 - math.hypot(x - x0 - along * dx, y - y0 - along * dy)
            if cover <= 0:
                continue
            cover = min(1.0, cover)
            at = (y * WIDTH + x) * 3
            for channel in range(3):
                pixels[at + channel] = round(pixels[at + channel] * (1 - cover) + colour[channel] * cover)


def _png(pixels: bytes) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    stride = WIDTH * 3
    rows = b"".join(b"\0" + pixels[at:at + stride] for at in range(0, len(pixels), stride))
    header = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def draw(code: str) -> bytes:
    """The code as a PNG: letters turned, bent and crossed by lines. Takes a moment, so use a thread."""
    chance = random.SystemRandom()
    pixels = bytearray(bytes(BACKGROUND) * (WIDTH * HEIGHT))
    for _ in range(90):
        spot = (chance.uniform(0, WIDTH), chance.uniform(0, HEIGHT))
        _line(pixels, spot, spot, chance.uniform(0.6, 1.8), [value // 2 for value in chance.choice(COLOURS)])

    phase, sway = chance.uniform(0, math.tau), chance.uniform(4, 7)

    def bend(x: float, y: float) -> tuple[float, float]:
        return x + 3 * math.sin(y / 17 + phase), y + sway * math.sin(x / 34 + phase)

    room = (WIDTH - 40) / LENGTH
    for index, character in enumerate(code):
        colour = chance.choice(COLOURS)
        size, turn = chance.uniform(9.5, 11.5), chance.uniform(-0.32, 0.32)
        middle_x = 20 + room * (index + 0.5) + chance.uniform(-5, 5)
        middle_y = HEIGHT / 2 + chance.uniform(-9, 9)
        for path in LETTERS[character]:
            for (ax, ay), (bx, by) in zip(path, path[1:], strict=False):
                points = []
                for part in range(5):
                    x = (ax + (bx - ax) * part / 4 - 2) * size
                    y = (ay + (by - ay) * part / 4 - 3) * size
                    points.append(bend(middle_x + x * math.cos(turn) - y * math.sin(turn),
                                       middle_y + x * math.sin(turn) + y * math.cos(turn)))
                for start, end in zip(points, points[1:], strict=False):
                    _line(pixels, start, end, STROKE, colour)

    for _ in range(3):
        colour, height = chance.choice(COLOURS), chance.uniform(30, HEIGHT - 30)
        tall, wide, shift = chance.uniform(8, 22), chance.uniform(30, 60), chance.uniform(0, math.tau)
        points = [(x, height + tall * math.sin(x / wide + shift)) for x in range(0, WIDTH + 12, 12)]
        for start, end in zip(points, points[1:], strict=False):
            _line(pixels, start, end, 1.1, colour)
    return _png(bytes(pixels))
