"""Reading and writing PNG with the standard library, because Doppler ships no image library."""

import struct
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_PIXELS = 1_200_000
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


class ImageError(ValueError):
    """Not a picture this module can read."""


def _chunks(data: bytes):
    if not data.startswith(SIGNATURE):
        raise ImageError("This is not a PNG image.")
    at = len(SIGNATURE)
    while at + 8 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, at)
        yield kind, data[at + 8:at + 8 + size]
        at += size + 12


def _unfilter(raw: bytes, stride: int, height: int, step: int) -> bytearray:
    out = bytearray(stride * height)
    above = bytearray(stride)
    for row in range(height):
        start = row * (stride + 1)
        method, line = raw[start], bytearray(raw[start + 1:start + 1 + stride])
        if method == 1:
            for i in range(step, stride):
                line[i] = (line[i] + line[i - step]) & 255
        elif method == 2:
            line = bytearray([(a + b) & 255 for a, b in zip(line, above, strict=True)])
        elif method == 3:
            for i in range(stride):
                left = line[i - step] if i >= step else 0
                line[i] = (line[i] + ((left + above[i]) >> 1)) & 255
        elif method == 4:
            for i in range(min(step, stride)):
                line[i] = (line[i] + above[i]) & 255
            for i in range(step, stride):
                left, up, corner = line[i - step], above[i], above[i - step]
                to_left, to_up = abs(up - corner), abs(left - corner)
                to_corner = abs(left + up - 2 * corner)
                if to_left <= to_up and to_left <= to_corner:
                    nearest = left
                else:
                    nearest = up if to_up <= to_corner else corner
                line[i] = (line[i] + nearest) & 255
        elif method != 0:
            raise ImageError("The PNG image is damaged.")
        out[row * stride:(row + 1) * stride] = line
        above = line
    return out


def _unpack(rows: bytearray, stride: int, width: int, depth: int) -> bytes:
    """One byte for each sample of an image with 1, 2 or 4 bits per pixel."""
    mask, out = (1 << depth) - 1, bytearray()
    for start in range(0, len(rows), stride):
        line = [
            (byte >> shift) & mask
            for byte in rows[start:start + stride] for shift in range(8 - depth, -1, -depth)
        ]
        out += bytes(line[:width])
    return bytes(out)


def size(data: bytes) -> tuple[int, int]:
    for kind, body in _chunks(data):
        if kind == b"IHDR" and len(body) == 13:
            return struct.unpack_from(">II", body)
        break
    raise ImageError("The PNG image is damaged.")


def decode(data: bytes, matte: tuple[int, int, int] = (0x31, 0x33, 0x38)) -> tuple[int, int, bytes]:
    """Width, height and RGB bytes. Transparent parts show `matte`."""
    header = palette = None
    transparency, packed = b"", bytearray()
    for kind, body in _chunks(data):
        if kind == b"IHDR" and len(body) == 13:
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            transparency = body
        elif kind == b"IDAT":
            packed += body
    if header is None:
        raise ImageError("The PNG image is damaged.")
    width, height, depth, color, _, _, interlaced = header
    if color not in _CHANNELS or depth not in (1, 2, 4, 8, 16) or interlaced:
        raise ImageError("This kind of PNG image is not supported.")
    if depth < 8 and _CHANNELS[color] != 1:
        raise ImageError("The PNG image is damaged.")
    if not 0 < width * height <= MAX_PIXELS:
        raise ImageError("The image is too large.")

    bits = _CHANNELS[color] * depth
    stride = (width * bits + 7) // 8
    expected = (stride + 1) * height
    try:
        # Never unpack more than the header promises.
        raw = zlib.decompressobj().decompress(bytes(packed), expected)
    except zlib.error as error:
        raise ImageError("The PNG image is damaged.") from error
    if len(raw) != expected:
        raise ImageError("The PNG image is damaged.")
    rows = _unfilter(raw, stride, height, max(1, bits // 8))
    if depth == 16:
        rows = rows[0::2]
    elif depth < 8:
        rows = _unpack(rows, stride, width, depth)
    rows = bytes(rows)

    alpha = None
    if color == 3:
        if not palette or max(rows) * 3 + 2 >= len(palette):
            raise ImageError("The PNG image is damaged.")
        table = palette.ljust(768, b"\0")
        planes = [rows.translate(table[channel:768:3]) for channel in range(3)]
        if transparency:
            alpha = rows.translate(transparency[:256].ljust(256, b"\xff"))
    elif color in (0, 4):
        gray = rows[0::_CHANNELS[color]]
        if depth < 8:
            top = (1 << depth) - 1
            gray = bytes(value * 255 // top for value in gray)
        planes = [gray] * 3
        alpha = rows[1::2] if color == 4 else None
    else:
        channels = _CHANNELS[color]
        planes = [rows[channel::channels] for channel in range(3)]
        alpha = rows[3::4] if color == 6 else None

    out = bytearray(width * height * 3)
    for channel, plane in enumerate(planes):
        if alpha is not None and min(alpha) < 255:
            back = matte[channel]
            plane = bytes([(value * a + back * (255 - a)) // 255 for value, a in zip(plane, alpha, strict=True)])
        out[channel::3] = plane
    return width, height, bytes(out)


def encode(width: int, height: int, rgb: bytes, level: int = 6) -> bytes:
    stride = width * 3
    # Each row as its difference to the row above, which packs far better. It
    # is subtracted for all bytes at once, inside one very large integer.
    count = len(rgb)
    high = int.from_bytes(b"\x80" * count, "little")
    now = int.from_bytes(rgb, "little")
    above = int.from_bytes((bytes(stride) + bytes(rgb))[:count], "little")
    low = high ^ int.from_bytes(b"\xff" * count, "little")
    delta = (((now | high) - (above & low)) ^ ((now ^ above ^ high) & high)).to_bytes(count, "little")
    rows = b"".join(b"\x02" + delta[at:at + stride] for at in range(0, count, stride))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return SIGNATURE + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows, level)) + chunk(b"IEND", b"")
