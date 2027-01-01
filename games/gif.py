"""Writing animations with the standard library.

A frame only holds the part that changed, and parts that come again are packed once.
Animations have no loop, so they stop at their last frame.
"""

import functools
import struct


@functools.lru_cache(maxsize=96)
def pack(pixels: bytes) -> bytes:
    """Colour numbers in the compression that GIF uses, cut into its small blocks."""
    following, size = 258, 9
    out, held, bits = bytearray(), 256, 9   # 256 starts a new table of codes.
    known: dict[int, int] = {}
    prefix = pixels[0]
    for value in pixels[1:]:
        key = prefix << 8 | value
        if (code := known.get(key)) is not None:
            prefix = code
            continue
        held |= prefix << bits
        bits += size
        while bits >= 8:
            out.append(held & 255)
            held >>= 8
            bits -= 8
        if following < 4096:
            known[key] = following
            following += 1
            if following > 1 << size and size < 12:
                size += 1
        else:
            held |= 256 << bits
            bits += size
            known.clear()
            following, size = 258, 9
        prefix = value
    held |= prefix << bits
    bits += size
    # The reader adds a code after this one too, which can make its codes longer.
    if following == 1 << size and size < 12:
        size += 1
    held |= 257 << bits     # The end.
    bits += size
    out += held.to_bytes((bits + 7) // 8, "little")
    blocks = b"".join(bytes((len(out[at:at + 255]),)) + out[at:at + 255] for at in range(0, len(out), 255))
    return b"\x08" + blocks + b"\0"


class Movie:
    def __init__(self, wide: int, high: int, palette: bytes):
        self.parts = [b"GIF89a", struct.pack("<HHBBB", wide, high, 0xF7, 0, 0), palette[:768].ljust(768, b"\0")]

    def add(self, x: int, y: int, wide: int, high: int, pixels: bytes, delay: int):
        """`delay` is how long the picture stays like this, in hundredths of a second."""
        self.parts += [b"\x21\xf9\x04", struct.pack("<BHB", 4, delay, 0), b"\0",
                       b"\x2c", struct.pack("<HHHHB", x, y, wide, high, 0), pack(bytes(pixels))]

    def finish(self) -> bytes:
        return b"".join((*self.parts, b"\x3b"))


def cut(pixels: bytes, stride: int, x: int, y: int, wide: int, high: int) -> bytes:
    """A rectangle out of a larger picture."""
    return b"".join(pixels[(y + row) * stride + x:(y + row) * stride + x + wide] for row in range(high))


def paste(pixels: bytearray, stride: int, x: int, y: int, wide: int, piece: bytes):
    for row in range(len(piece) // wide):
        pixels[(y + row) * stride + x:(y + row) * stride + x + wide] = piece[row * wide:(row + 1) * wide]


def nearest(palette: bytes, colour) -> int:
    """The number of the most similar colour."""
    return min(range(256), key=lambda index: sum(
        (palette[index * 3 + channel] - colour[channel]) ** 2 for channel in range(3)))
