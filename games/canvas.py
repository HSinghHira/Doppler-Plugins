"""Putting pictures, text and shapes on top of each other with the standard library.

Nothing here waits, so call it in a thread.
"""

import functools
import math
from pathlib import Path

from . import font, png

ASSETS = Path(__file__).with_name("assets")
WHITE, GOLD, MUTED = (255, 255, 255), (255, 209, 102), (176, 184, 224)
GREEN, RED = (74, 222, 128), (251, 113, 133)


def file(name: str) -> bytes:
    """A picture that is sent as it is."""
    return (ASSETS / f"{name}.png").read_bytes()


@functools.lru_cache(maxsize=256)
def indexed(name: str) -> tuple[int, int, bytes, bytes, bytes]:
    """Width, height, palette, the transparency of its colours, and the colour of each pixel by number.

    All pictures in the assets have a palette of up to 256 colours and 8 bits or fewer.
    """
    wide = high = depth = 0
    palette, alpha, packed = b"", b"", b""
    for kind, body in png._chunks(file(name)):
        if kind == b"IHDR":
            wide, high, depth = int.from_bytes(body[:4], "big"), int.from_bytes(body[4:8], "big"), body[8]
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            alpha = body
        elif kind == b"IDAT":
            packed += body
    stride = (wide * depth + 7) // 8
    rows = png._unfilter(png.zlib.decompress(packed), stride, high, 1)
    pixels = bytes(rows) if depth == 8 else png._unpack(rows, stride, wide, depth)
    return wide, high, palette.ljust(768, b"\0"), alpha.ljust(256, b"\xff"), pixels


def colours(pixels: bytes, palette: bytes) -> bytearray:
    out = bytearray(len(pixels) * 3)
    for channel in range(3):
        out[channel::3] = pixels.translate(palette[channel:768:3])
    return out


class Sprite:
    """A picture to put on others, sorted into full and partly transparent pixels."""

    def __init__(self, name: str):
        self.width, self.height, palette, alpha, pixels = indexed(name)
        self.rgb = bytes(colours(pixels, palette))
        self.rows = []
        cover = pixels.translate(alpha)
        for row in range(self.height):
            line, runs, edges, start = cover[row * self.width:(row + 1) * self.width], [], [], None
            for column, value in enumerate(line):
                if value == 255:
                    start = column if start is None else start
                    continue
                if start is not None:
                    runs.append((start, column))
                    start = None
                if value:
                    edges.append((column, value))
            if start is not None:
                runs.append((start, self.width))
            self.rows.append((runs, edges))


sprite = functools.lru_cache(maxsize=128)(Sprite)


@functools.lru_cache(maxsize=8)
def _scene(name: str) -> tuple[int, int, bytes]:
    wide, high, palette, _, pixels = indexed(name)
    return wide, high, bytes(colours(pixels, palette))


@functools.lru_cache(maxsize=512)
def _mask(words: str, name: str, size: float):
    return font.draw(words, name, size)


def scaled(picture: tuple[int, int, bytes], size: int) -> bytes:
    """The middle square of a picture in another size. Each new pixel is the average of a few old ones."""
    wide, high, data = picture
    side = min(wide, high)
    left, top, out = (wide - side) // 2, (high - side) // 2, bytearray()
    spots = [[min(side - 1, int((index + part) * side / size)) for part in (0.17, 0.5, 0.83)] for index in range(size)]
    for rows in spots:
        lines = [data[((top + row) * wide + left) * 3:((top + row) * wide + left + side) * 3] for row in rows]
        for columns in spots:
            for channel in range(3):
                out.append(sum(line[column * 3 + channel] for line in lines for column in columns) // 9)
    return bytes(out)


class Canvas:
    """A scene from the assets that can be drawn on. Whatever does not fit is cut off."""

    def __init__(self, name: str):
        self.width, self.height, data = _scene(name)
        self.data = bytearray(data)

    def png(self) -> bytes:
        return png.encode(self.width, self.height, self.data)

    def _blend(self, at: int, colour, part: float):
        data = self.data
        for channel in range(3):
            old = data[at + channel]
            data[at + channel] = int(old + (colour[channel] - old) * part + 0.5)

    def stamp(self, name: str, x: float, y: float, middle: bool = False, dim: float = 0):
        """`dim` lets that much of the background show through."""
        picture, data, wide = sprite(name), self.data, self.width
        left = round(x - picture.width / 2) if middle else round(x)
        top = round(y - picture.height / 2) if middle else round(y)
        for row, (runs, edges) in enumerate(picture.rows):
            if not 0 <= top + row < self.height:
                continue
            source, target = row * picture.width * 3, ((top + row) * wide + left) * 3
            for start, end in runs:
                start, end = max(start, -left), min(end, wide - left)
                if start >= end:
                    continue
                piece = picture.rgb[source + start * 3:source + end * 3]
                if dim:
                    below = data[target + start * 3:target + end * 3]
                    piece = bytes([int(a + (b - a) * dim) for a, b in zip(piece, below, strict=True)])
                data[target + start * 3:target + end * 3] = piece
            for column, value in edges:
                if 0 <= left + column < wide:
                    at = source + column * 3
                    self._blend(target + column * 3, picture.rgb[at:at + 3], value * (1 - dim) / 255)

    def shade(self, row: int, start: int, end: int, colour, opacity: float):
        """One row of a flat, partly transparent shape."""
        start, end = max(0, start), min(self.width, end)
        if start >= end or not 0 <= row < self.height:
            return
        for channel in range(3):
            piece = slice((row * self.width + start) * 3 + channel, (row * self.width + end) * 3, 3)
            self.data[piece] = self.data[piece].translate(_tint(colour[channel], round(opacity * 100)))

    def box(self, x: float, y: float, wide: float, high: float, radius: float, colour, opacity: float = 1.0):
        """A rounded rectangle from its top left corner. Radius as half the height makes a pill or a circle."""
        for row in range(math.floor(y), math.ceil(y + high)):
            middle = row + 0.5
            depth = max(0.0, radius - min(middle - y, y + high - middle))
            if depth >= radius > 0:
                continue
            inset = radius - math.sqrt(radius * radius - depth * depth) if depth else 0.0
            left, right = x + inset, x + wide - inset
            first, last = math.ceil(left), math.floor(right)
            self.shade(row, first, last, colour, opacity)
            for column, part in ((first - 1, first - left), (last, right - last)):
                if part > 0 and 0 <= column < self.width and 0 <= row < self.height:
                    self._blend((row * self.width + column) * 3, colour, part * opacity)

    def dot(self, x: float, y: float, size: float, colour, opacity: float = 1.0):
        self.box(x - size / 2, y - size / 2, size, size, size / 2, colour, opacity)

    def face(self, picture: tuple[int, int, bytes], x: float, y: float, size: int):
        """A photo as a circle, by its middle."""
        pixels = scaled(picture, size)
        left, top, half = round(x - size / 2), round(y - size / 2), size / 2
        for row in range(size):
            wide = math.sqrt(max(0.0, half * half - (row + 0.5 - half) ** 2))
            first, last = math.ceil(half - wide), math.floor(half + wide)
            if not 0 <= top + row < self.height or first >= last:
                continue
            start = ((top + row) * self.width + left) * 3
            self.data[start + first * 3:start + last * 3] = pixels[(row * size + first) * 3:(row * size + last) * 3]
            for column, part in ((first - 1, first - half + wide), (last, half + wide - last)):
                if part > 0 and 0 <= column < size:
                    at = (row * size + column) * 3
                    self._blend(start + column * 3, pixels[at:at + 3], part)

    def stroke(self, points: list[tuple[float, float]], thick: float, colour):
        """A line through points, with round ends."""
        for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
            steps = max(1, math.ceil(math.hypot(x1 - x0, y1 - y0) / 1.5))
            for step in range(steps + 1):
                self.dot(x0 + (x1 - x0) * step / steps, y0 + (y1 - y0) * step / steps, thick, colour)

    def text(self, words, x: float, y: float, size: float, colour=WHITE, align: str = "left", room: float = 0,
             name: str = "rounded"):
        """`y` is the middle of the capitals. Text that is longer than `room` gets smaller, then shorter."""
        words = str(words)
        if room:
            words, size = font.fit(words, name, size, room)
        wide = font.measure(words, name, size)
        dx, dy, across, down, cover = _mask(words, name, round(size, 2))
        left = round(x - wide * {"left": 0, "center": 0.5, "right": 1}[align]) + dx
        top = round(y + size * 0.35) + dy
        solid, data = bytes(colour), self.data
        for row in range(max(0, -top), min(down, self.height - top)):
            line = cover[row * across:(row + 1) * across]
            if not (stripped := line.lstrip(b"\0")):
                continue
            start = ((top + row) * self.width + left) * 3
            for column in range(max(across - len(stripped), -left), min(len(line.rstrip(b"\0")), self.width - left)):
                value = line[column]
                if value == 255:
                    data[start + column * 3:start + column * 3 + 3] = solid
                elif value:
                    self._blend(start + column * 3, colour, value / 255)


@functools.lru_cache(maxsize=512)
def _tint(value: int, percent: int) -> bytes:
    return bytes(round(old + (value - old) * percent / 100) for old in range(256))
