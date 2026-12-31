"""Drawing text from TrueType fonts with the standard library."""

import functools
import math
import struct
import unicodedata
from pathlib import Path

FOLDER = Path(__file__).parent / "assets" / "fonts"
# id: (file, name on the page)
FONTS = {
    "sans": ("NotoSans-Bold.ttf", "Clean"),
    "rounded": ("Poppins-Bold.ttf", "Modern"),
    "tall": ("BebasNeue-Regular.ttf", "Tall capitals"),
    "serif": ("DMSerifDisplay-Regular.ttf", "Elegant"),
    "script": ("Pacifico-Regular.ttf", "Handwritten"),
    "pixel": ("PressStart2P-Regular.ttf", "Pixel"),
}
FALLBACK = "sans"


class Font:
    def __init__(self, data: bytes):
        self.data = data
        count = struct.unpack_from(">H", data, 4)[0]
        self.tables = {}
        for index in range(count):
            tag, _, offset, _ = struct.unpack_from(">4sIII", data, 12 + index * 16)
            self.tables[tag] = offset
        self.units, = struct.unpack_from(">H", data, self.tables[b"head"] + 18)
        self.long_offsets, = struct.unpack_from(">h", data, self.tables[b"head"] + 50)
        self.ascent, self.descent = struct.unpack_from(">hh", data, self.tables[b"hhea"] + 4)
        self.metrics, = struct.unpack_from(">H", data, self.tables[b"hhea"] + 34)
        self.glyphs = self._characters()
        self._outline = functools.lru_cache(maxsize=512)(self._read_outline)

    def _characters(self) -> dict[int, int]:
        data, start = self.data, self.tables[b"cmap"]
        found: dict[int, int] = {}
        for index in range(struct.unpack_from(">H", data, start + 2)[0]):
            platform, encoding, offset = struct.unpack_from(">HHI", data, start + 4 + index * 8)
            at = start + offset
            kind, = struct.unpack_from(">H", data, at)
            if (platform, encoding) not in ((3, 1), (3, 10), (0, 3), (0, 4)):
                continue
            if kind == 12:
                for group in range(struct.unpack_from(">I", data, at + 12)[0]):
                    first, last, glyph = struct.unpack_from(">III", data, at + 16 + group * 12)
                    found.update((code, glyph + code - first) for code in range(first, last + 1))
            elif kind == 4:
                double, = struct.unpack_from(">H", data, at + 6)
                ends, starts = at + 14, at + 16 + double
                for segment in range(0, double, 2):
                    last, = struct.unpack_from(">H", data, ends + segment)
                    first, = struct.unpack_from(">H", data, starts + segment)
                    delta, = struct.unpack_from(">H", data, starts + double + segment)
                    where = starts + 2 * double + segment
                    shift, = struct.unpack_from(">H", data, where)
                    for code in range(first, min(last, 0xFFFE) + 1):
                        glyph = code
                        if shift:
                            glyph, = struct.unpack_from(">H", data, where + shift + 2 * (code - first))
                            if not glyph:
                                continue
                        found.setdefault(code, (glyph + delta) & 0xFFFF)
        return found

    def advance(self, glyph: int) -> int:
        return struct.unpack_from(">H", self.data, self.tables[b"hmtx"] + 4 * min(glyph, self.metrics - 1))[0]

    def outline(self, glyph: int) -> list:
        """Closed curves, each a list of (x, y, on the curve) in font units."""
        return self._outline(glyph, 0)

    def _read_outline(self, glyph: int, depth: int) -> list:
        data, loca = self.data, self.tables[b"loca"]
        if self.long_offsets:
            begin, end = struct.unpack_from(">II", data, loca + glyph * 4)
        else:
            begin, end = (2 * value for value in struct.unpack_from(">HH", data, loca + glyph * 2))
        if begin == end:
            return []
        at = self.tables[b"glyf"] + begin
        contours, = struct.unpack_from(">h", data, at)
        at += 10
        return self._simple(at, contours) if contours >= 0 else self._compound(at, depth)

    def _simple(self, at: int, contours: int) -> list:
        data = self.data
        ends = struct.unpack_from(f">{contours}H", data, at)
        at += contours * 2
        at += 2 + struct.unpack_from(">H", data, at)[0]
        points = ends[-1] + 1 if ends else 0
        flags: list[int] = []
        while len(flags) < points:
            flag = data[at]
            at += 1
            flags.append(flag)
            if flag & 8:
                flags += [flag] * data[at]
                at += 1
        axes = []
        for short, same in ((2, 16), (4, 32)):
            value, values = 0, []
            for flag in flags:
                if flag & short:
                    value += data[at] if flag & same else -data[at]
                    at += 1
                elif not flag & same:
                    value += struct.unpack_from(">h", data, at)[0]
                    at += 2
                values.append(value)
            axes.append(values)
        shape = [(x, y, bool(flag & 1)) for x, y, flag in zip(*axes, flags, strict=True)]
        return [shape[a:b + 1] for a, b in zip((0, *(end + 1 for end in ends)), ends, strict=False)]

    def _compound(self, at: int, depth: int) -> list:
        """A glyph made of others, such as a letter and its accent."""
        data, shape = self.data, []
        more = depth < 6
        while more:
            flags, glyph = struct.unpack_from(">HH", data, at)
            at += 4
            dx, dy = struct.unpack_from(">hh" if flags & 1 else ">bb", data, at)
            at += 4 if flags & 1 else 2
            if not flags & 2:
                dx = dy = 0  # Aligned by points, which none of the fonts here use.
            a, b, c, d = 1.0, 0.0, 0.0, 1.0
            if flags & 8:
                a = d = struct.unpack_from(">h", data, at)[0] / 16384
                at += 2
            elif flags & 0x40:
                a, d = (value / 16384 for value in struct.unpack_from(">hh", data, at))
                at += 4
            elif flags & 0x80:
                a, b, c, d = (value / 16384 for value in struct.unpack_from(">hhhh", data, at))
                at += 8
            for contour in self._outline(glyph, depth + 1):
                shape.append([(a * x + c * y + dx, b * x + d * y + dy, on) for x, y, on in contour])
            more = bool(flags & 0x20)
        return shape


@functools.cache
def load(name: str) -> Font:
    return Font((FOLDER / FONTS[name][0]).read_bytes())


def _place(character: str, name: str) -> tuple[Font, int] | None:
    for font in (load(name), load(FALLBACK)):
        if ord(character) in font.glyphs:
            return font, font.glyphs[ord(character)]
    return None


def _glyphs(text: str, name: str) -> tuple[list, set]:
    """What to draw, and the characters that no font here has."""
    found, missing = [], set()
    for character in unicodedata.normalize("NFC", text):
        # Decorated letters, as many names have them, become plain ones.
        for simple in character if _place(character, name) else unicodedata.normalize("NFKC", character):
            place = _place(simple, name)
            if place:
                found.append(place)
            elif unicodedata.category(simple)[0] not in "CM":
                missing.add(simple)
    return found, missing


def missing(text: str, name: str = FALLBACK) -> set[str]:
    return _glyphs(text, name)[1]


def drawable(text: str) -> bool:
    """Whether enough of a name can be drawn. Emoji may be left out, letters may not."""
    found, absent = _glyphs(text, FALLBACK)
    letters = any(unicodedata.category(character)[0] in "LN" for character in absent)
    return not letters and any(font.outline(glyph) for font, glyph in found)


def measure(text: str, name: str, size: float) -> float:
    return sum(font.advance(glyph) * size / font.units for font, glyph in _glyphs(text, name)[0])


def fit(text: str, name: str, size: int, room: float) -> tuple[str, float]:
    """Make long text smaller, down to half its size, and then shorter."""
    width = measure(text, name, size)
    if width <= room:
        return text, size
    smallest = size / 2
    if width / 2 <= room:
        return text, size * room / width
    while text and measure(text + "…", name, smallest) > room:
        text = text[:-1]
    return text.rstrip() + "…", smallest


def _segments(contour: list, scale: float, dx: float, dy: float, detail: int):
    """The straight lines that make up one curve, in pixels."""
    points = [(dx + x * scale, dy - y * scale, on) for x, y, on in contour]
    full = []
    for index, (x, y, on) in enumerate(points):
        px, py, before = points[index - 1]
        if not on and not before:
            full.append(((x + px) / 2, (y + py) / 2, True))  # Implied by the format.
        full.append((x, y, on))
    first = next((index for index, point in enumerate(full) if point[2]), None)
    if first is None:
        return
    full = full[first:] + full[:first + 1]
    x0, y0, _ = full[0]
    index = 1
    while index < len(full):
        x1, y1, on = full[index]
        if on:
            yield x0, y0, x1, y1
            x0, y0 = x1, y1
            index += 1
            continue
        x2, y2, _ = full[index + 1]
        px, py = x0, y0
        for step in range(1, detail + 1):
            t = step / detail
            u = 1 - t
            x, y = u * u * x0 + 2 * u * t * x1 + t * t * x2, u * u * y0 + 2 * u * t * y1 + t * t * y2
            yield px, py, x, y
            px, py = x, y
        x0, y0 = x2, y2
        index += 2


def _add_line(area: list, width: int, x0: float, y0: float, x1: float, y1: float):
    """Add how much of each pixel lies to the right of a line, signed by its direction."""
    if y0 == y1:
        return
    sign = 1.0
    if y0 > y1:
        x0, y0, x1, y1, sign = x1, y1, x0, y0, -1.0
    slope, x = (x1 - x0) / (y1 - y0), x0
    for row in range(int(y0), math.ceil(y1)):
        tall = min(row + 1, y1) - max(row, y0)
        after = x + slope * tall
        amount = sign * tall
        left, right = (x, after) if x < after else (after, x)
        first, last = int(left), math.ceil(right)
        at = row * width + first
        if last <= first + 1:
            part = (x + after) / 2 - first
            area[at] += amount * (1 - part)
            area[at + 1] += amount * part
        else:
            # The line crosses several pixels of this row.
            per = 1 / (right - left)
            covered = 0.0
            for column in range(first, last):
                a, b = max(left, column), min(right, column + 1)
                # Everything right of the line inside this pixel, plus what
                # earlier pixels already passed on.
                total = (b - a) * per * (column + 1 - (a + b) / 2) + (a - left) * per
                area[at] += amount * (total - covered)
                covered = total
                at += 1
            area[at] += amount * (1 - covered)
        x = after


def draw(text: str, name: str, size: float) -> tuple[int, int, int, int, bytes]:
    """A mask for the text: its offset from the pen position, width, height and coverage."""
    glyphs = _glyphs(text, name)[0]
    pad = math.ceil(size * 0.6)
    ascent = max((font.ascent * size / font.units for font, _ in glyphs), default=0)
    descent = max((-font.descent * size / font.units for font, _ in glyphs), default=0)
    long = sum(font.advance(glyph) * size / font.units for font, glyph in glyphs)
    width, height = math.ceil(long) + 2 * pad + 2, math.ceil(ascent + descent) + 2 * pad
    area, pen, base = [0.0] * (width * height + 2), float(pad), pad + ascent
    detail = 3 if size < 40 else 5
    for font, glyph in glyphs:
        scale = size / font.units
        for contour in font.outline(glyph):
            for x0, y0, x1, y1 in _segments(contour, scale, pen, base, detail):
                if min(x0, x1, y0, y1) >= 0 and max(x0, x1) < width - 1 and max(y0, y1) < height:
                    _add_line(area, width, x0, y0, x1, y1)
        pen += font.advance(glyph) * scale
    mask = bytearray(width * height)
    for row in range(height):
        start, total = row * width, 0.0
        line = area[start:start + width]
        if not any(line):
            continue
        for column, change in enumerate(line):
            total += change
            if total > 0.004 or total < -0.004:
                mask[start + column] = min(255, int(abs(total) * 255 + 0.5))
    return -pad, -round(base), width, height, bytes(mask)
