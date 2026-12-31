"""Drawing a card from its design. Nothing here waits, so call it in a thread."""

import functools
import math
from pathlib import Path

from . import curve, font, png
from .design import HEIGHT, MARGIN, WIDTH, rgb
from .messages import fill_in

ASSETS = Path(__file__).parent / "assets"
STRIDE = WIDTH * 3
SAMPLES = {
    "dusk": "Mountains at dusk", "aurora": "Northern lights", "space": "Deep space", "waves": "Waves",
    "city": "City at night", "forest": "Misty forest", "party": "Confetti", "shapes": "Shapes",
}
PEOPLE = {"mika": "Mika", "juno": "Juno", "otis": "Otis"}
STANDINGS = {
    "mika": {"xp": 9_300, "rank": 3, "messages": 465},
    "juno": {"xp": 187_000, "rank": 1, "messages": 9_350},
    "otis": {"xp": 130, "rank": 248, "messages": 7},
}


@functools.lru_cache(maxsize=4)
def sample_background(name: str) -> bytes:
    return png.decode((ASSETS / "backgrounds" / f"{name}.png").read_bytes())[2]


def cover(picture: tuple[int, int, bytes]) -> bytes:
    """The middle of a larger picture, made as small as a card."""
    width, height, data = picture
    ratio = min(width / WIDTH, height / HEIGHT)
    left, top = (width - WIDTH * ratio) / 2, (height - HEIGHT * ratio) / 2
    columns = [range(int(left + x * ratio), max(int(left + (x + 1) * ratio), int(left + x * ratio) + 1))
               for x in range(WIDTH)]
    out = bytearray()
    for y in range(HEIGHT):
        first = int(top + y * ratio)
        rows = range(first, max(int(top + (y + 1) * ratio), first + 1))
        starts = [row * width * 3 for row in rows]
        for places in columns:
            amount = len(places) * len(starts)
            for channel in range(3):
                total = sum(data[start + x * 3 + channel] for start in starts for x in places)
                out.append((total + amount // 2) // amount)
    return bytes(out)


def share(xp: int) -> float:
    """How much of the current level is done, from 0 to 1."""
    now = curve.progress(xp)
    return min(1.0, now["into"] / now["needed"])


@functools.lru_cache(maxsize=4)
def sample_avatar(name: str) -> tuple[int, int, bytes]:
    return png.decode((ASSETS / "avatars" / f"{name}.png").read_bytes())


def _mix(a, b, part: float) -> tuple[int, ...]:
    return tuple(round(x + (y - x) * part) for x, y in zip(a, b, strict=True))


def _gradient(start, end, direction: str) -> bytes:
    if direction == "down":
        return b"".join(bytes(_mix(start, end, row / (HEIGHT - 1))) * WIDTH for row in range(HEIGHT))
    # One long row of colours; a diagonal shows a later part of it further down.
    length = WIDTH + (HEIGHT if direction == "diagonal" else 0)
    ramp = b"".join(bytes(_mix(start, end, column / (length - 1))) for column in range(length))
    if direction == "diagonal":
        return b"".join(ramp[row * 3:row * 3 + STRIDE] for row in range(HEIGHT))
    return ramp[:STRIDE] * HEIGHT


def background(design: dict, upload: bytes | None) -> bytes:
    """`upload` is the operator's own picture, or None when it is gone."""
    chosen = design["background"]
    if chosen["kind"] == "sample":
        base = sample_background(chosen["sample"])
    elif chosen["kind"] == "upload" and upload is not None:
        base = upload
    elif chosen["kind"] == "gradient":
        base = _gradient(rgb(chosen["color"]), rgb(chosen["color2"]), chosen["direction"])
    else:
        base = bytes(rgb(chosen["color"])) * (WIDTH * HEIGHT)
    if design["dim"]:
        base = base.translate(bytes(value * (100 - design["dim"]) // 100 for value in range(256)))
    return base


def _spans(cx: float, cy: float, width: float, height: float, radius: float):
    """The rows of a rounded rectangle: row, first and last full pixel, and the softer edge pixels."""
    left, top = cx - width / 2, cy - height / 2
    right, bottom = left + width, top + height
    for row in range(max(0, math.floor(top)), min(HEIGHT, math.ceil(bottom))):
        lines = []
        for part in range(4):
            y = row + (part + 0.5) / 4
            if not top <= y <= bottom:
                continue
            depth = max(0.0, radius - min(y - top, bottom - y))
            inset = radius - math.sqrt(max(0.0, radius * radius - depth * depth)) if depth else 0.0
            lines.append((max(0.0, left + inset), min(float(WIDTH), right - inset)))
        lines = [(a, b) for a, b in lines if a < b]
        if not lines:
            continue
        first, last = math.ceil(max(a for a, _ in lines)), math.floor(min(b for _, b in lines))
        if len(lines) < 4 or first >= last:
            first = last = math.ceil(max(a for a, _ in lines))
        edges = []
        begin, end = math.floor(min(a for a, _ in lines)), math.ceil(max(b for _, b in lines))
        for column in (*range(begin, first), *range(last, end)):
            part = sum(max(0.0, min(b, column + 1) - max(a, column)) for a, b in lines) / 4
            if part > 0:
                edges.append((column, part))
        yield row, first, last, edges


def _blend(canvas: bytearray, at: int, color, part: float):
    for channel in range(3):
        old = canvas[at + channel]
        canvas[at + channel] = round(old + (color[channel] - old) * part)


def _shape(canvas: bytearray, box, radius: float, color, opacity: float = 1.0):
    tables = [bytes(round(old + (value - old) * opacity) for old in range(256)) for value in color]
    for row, first, last, edges in _spans(*box, radius):
        start = row * STRIDE
        for column, part in edges:
            _blend(canvas, start + column * 3, color, part * opacity)
        for channel, table in enumerate(tables):
            piece = slice(start + first * 3 + channel, start + last * 3, 3)
            canvas[piece] = canvas[piece].translate(table)


def _scale(picture: tuple[int, int, bytes], size: int) -> bytes:
    """The middle square of a picture, in another size."""
    width, height, data = picture
    side = min(width, height)
    left, top = (width - side) // 2, (height - side) // 2
    places = []
    for index in range(size):
        exact = max(0.0, min(side - 1.0, (index + 0.5) * side / size - 0.5))
        low = min(int(exact), max(0, side - 2))
        places.append((low, min(low + 1, side - 1), exact - low))
    out = bytearray(size * size * 3)
    at = 0
    for low, high, down in places:
        upper = data[((top + low) * width + left) * 3:][:side * 3]
        lower = data[((top + high) * width + left) * 3:][:side * 3]
        line = [a + (b - a) * down for a, b in zip(upper, lower, strict=True)]
        for near, far, along in places:
            near, far = near * 3, far * 3
            for channel in range(3):
                value = line[near + channel]
                out[at] = int(value + (line[far + channel] - value) * along + 0.5)
                at += 1
    return bytes(out)


def _avatar(canvas: bytearray, design: dict, picture: tuple[int, int, bytes]):
    size, x, y, ring = design["size"], design["x"], design["y"], design["ring"]

    def radius(length: float) -> float:
        return length * {"circle": 0.5, "rounded": 0.22, "square": 0.0}[design["shape"]]

    if ring:
        _shape(canvas, (x, y, size + 2 * ring, size + 2 * ring), radius(size) + ring if radius(size) else 0,
               rgb(design["ring_color"]))
    pixels = _scale(picture, size)
    left, top = x - size // 2, y - size // 2
    for row, first, last, edges in _spans(left + size / 2, top + size / 2, size, size, radius(size)):
        start, source = row * STRIDE, (row - top) * size * 3
        canvas[start + first * 3:start + last * 3] = pixels[source + (first - left) * 3:source + (last - left) * 3]
        for column, part in edges:
            at = source + (column - left) * 3
            _blend(canvas, start + column * 3, pixels[at:at + 3], part)


def _stamp(canvas: bytearray, mask, x: int, y: int, color, opacity: float = 1.0):
    dx, dy, width, height, coverage = mask
    left, top = x + dx, y + dy
    solid = bytes(color)
    for row in range(max(0, -top), min(height, HEIGHT - top)):
        line = coverage[row * width:(row + 1) * width]
        stripped = line.lstrip(b"\0")
        if not stripped:
            continue
        begin = max(width - len(stripped), -left)
        start = (top + row) * STRIDE + left * 3
        for column in range(begin, min(len(line.rstrip(b"\0")), WIDTH - left)):
            value = line[column]
            if value == 255 and opacity == 1.0:
                at = start + column * 3
                canvas[at:at + 3] = solid
            elif value:
                _blend(canvas, start + column * 3, color, value * opacity / 255)


def _text(canvas: bytearray, line: dict, values: dict):
    text = " ".join(fill_in(line["text"], values).split())
    if not text:
        return
    room = {
        "left": WIDTH - MARGIN - line["x"], "right": line["x"] - MARGIN,
        "center": 2 * min(line["x"], WIDTH - line["x"]) - 2 * MARGIN,
    }[line["align"]]
    text, size = font.fit(text, line["font"], line["size"], max(min(room, line["width"]), 20))
    mask = font.draw(text, line["font"], size)
    width = font.measure(text, line["font"], size)
    x = round(line["x"] - width * {"left": 0, "center": 0.5, "right": 1}[line["align"]])
    y = round(line["y"] + size * 0.35)  # From the middle of capitals to the line they stand on.
    if line["shadow"]:
        away = max(1, round(size / 18))
        _stamp(canvas, mask, x + away, y + away, (0, 0, 0), 0.55)
    _stamp(canvas, mask, x, y, rgb(line["color"]))


def _bar(canvas: bytearray, design: dict, done: float):
    x, y, width, height = design["x"], design["y"], design["width"], design["height"]
    radius = height / 2 if design["round"] else 0
    _shape(canvas, (x + width / 2, y, width, height), radius, rgb(design["back"]), design["opacity"] / 100)
    # Never shorter than its rounded ends, so that it keeps its shape.
    filled = max(width * done, min(height, width) if design["round"] else 0)
    if done > 0:
        _shape(canvas, (x + filled / 2, y, filled, height), min(radius, filled / 2), rgb(design["color"]))


def render(
    design: dict, values: dict, picture: tuple[int, int, bytes], done: float, upload: bytes | None = None
) -> bytes:
    """The finished card as a PNG."""
    canvas = bytearray(background(design, upload))
    if design["panel"]:
        box = (WIDTH / 2, HEIGHT / 2, WIDTH - 2 * MARGIN, HEIGHT - 2 * MARGIN)
        _shape(canvas, box, 12, (0, 0, 0), design["panel"] / 100)
    if design["avatar"]["show"]:
        _avatar(canvas, design["avatar"], picture)
    if design["bar"]["show"]:
        _bar(canvas, design["bar"], done)
    for line in design["texts"]:
        _text(canvas, line, values)
    return png.encode(WIDTH, HEIGHT, bytes(canvas))


def undrawable(design: dict, values: dict) -> str:
    """Characters in the texts that are left out of the picture."""
    found = set()
    for line in design["texts"]:
        found |= font.missing(fill_in(line["text"], values), line["font"])
    return "".join(sorted(found))


def thumbnail(pixels: bytes, step: int = 3) -> bytes:
    """A small version of a background."""
    out = bytearray()
    for row in range(step // 2, HEIGHT, step):
        line = pixels[row * STRIDE:(row + 1) * STRIDE]
        small = bytearray(WIDTH // step * 3)
        for channel in range(3):
            small[channel::3] = line[step // 2 * 3 + channel::step * 3]
        out += small
    return png.encode(WIDTH // step, HEIGHT // step, bytes(out))
