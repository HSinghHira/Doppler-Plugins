"""The chart in Discord: messages above, voice time below. Nothing here waits, so call it in a thread."""

import functools
import math
from datetime import date

from . import font, png

WIDTH, HEIGHT = 960, 520
STRIDE = WIDTH * 3
LEFT, RIGHT = 84, 28
SURFACE, GRID = (0x2B, 0x2D, 0x31), (0x43, 0x45, 0x4C)
INK, MUTED = (0xF2, 0xF3, 0xF5), (0xB5, 0xBA, 0xC1)
# The same colours as on the dashboard page, which were checked for colour blindness.
PARTS = (("messages", "Messages", (0x33, 0x8C, 0xED), 1), ("voice", "Voice time, in hours", (0xE7, 0x66, 0x24), 3600))
TOPS = (74, 314)        # Where each plot begins.
PLOT = 150              # How tall each plot is.
LABELS = 8              # At most so many dates.


def nice_top(highest: float) -> float:
    """A round number that the highest bar fits under, and that can be halved."""
    if highest <= 0:
        return 2
    size = 10 ** math.floor(math.log10(highest))
    return next(step * size for step in (1, 2, 4, 5, 6, 8, 10) if step * size >= highest * 0.999999)


def short(number: float) -> str:
    for size, letter in ((1_000_000, "M"), (10_000, "K")):
        if number >= size:
            return f"{number / (1000 if letter == 'K' else size):.1f}".removesuffix(".0") + letter
    return f"{number:,.2f}".rstrip("0").rstrip(".") if number % 1 else f"{number:,.0f}"


def _box(canvas: bytearray, x0: int, y0: int, x1: int, y1: int, color, radius: int = 0):
    """A rectangle whose two upper corners can be round."""
    for row in range(y0, y1):
        inset, edge = 0, 0.0
        if row - y0 < radius:
            up = radius - (row - y0) - 0.5
            exact = radius - math.sqrt(radius * radius - up * up)
            inset, edge = math.ceil(exact), math.ceil(exact) - exact
        start, end = x0 + inset, x1 - inset
        if start < end:
            at = row * STRIDE
            canvas[at + start * 3:at + end * 3] = bytes(color) * (end - start)
            if edge:
                _blend(canvas, at + (start - 1) * 3, color, edge)
                _blend(canvas, at + end * 3, color, edge)


def _blend(canvas: bytearray, at: int, color, part: float):
    for channel in range(3):
        old = canvas[at + channel]
        canvas[at + channel] = round(old + (color[channel] - old) * part)


@functools.lru_cache(maxsize=256)
def _mask(text: str, size: int):
    return font.draw(text, "sans", size), font.measure(text, "sans", size)


def _write(canvas: bytearray, text: str, x: float, y: float, size: int, color, align: float = 0.0):
    """Text whose capitals have their middle at `y`. `align` is 0 for left, 0.5 for middle and 1 for right."""
    (dx, dy, width, height, coverage), long = _mask(text, size)
    left, top = round(x - long * align) + dx, round(y + size * 0.35) + dy
    for row in range(max(0, -top), min(height, HEIGHT - top)):
        for column in range(max(0, -left), min(width, WIDTH - left)):
            if value := coverage[row * width + column]:
                _blend(canvas, (top + row) * STRIDE + (left + column) * 3, color, value / 255)


def _dates(series: list[dict]) -> dict[int, str]:
    """Which bars get a date: evenly spread, and always the newest."""
    step = math.ceil(len(series) / LABELS)
    days = {index: date.fromisoformat(series[index]["from"]) for index in range(len(series) - 1, -1, -step)}
    return {index: f"{day.day} {day:%b}" for index, day in days.items()}


def render(series: list[dict]) -> bytes:
    """The finished chart as a PNG. Each entry of `series` is one bar in both plots."""
    canvas = bytearray(bytes(SURFACE) * (WIDTH * HEIGHT))
    slot = (WIDTH - LEFT - RIGHT) / len(series)
    thick = max(1, min(24, round(slot) - 2))
    dates = _dates(series)
    for (key, title, color, unit), top in zip(PARTS, TOPS, strict=True):
        values = [bar[key] / unit for bar in series]
        base, limit = top + PLOT, nice_top(max(values))
        _box(canvas, LEFT, top - 46, LEFT + 12, top - 34, color)
        _write(canvas, title, LEFT + 20, top - 40, 20, INK)
        for part in (0, 1, 2):
            y = base - PLOT * part // 2
            _box(canvas, LEFT, y, WIDTH - RIGHT, y + 1, GRID)
            _write(canvas, short(limit * part / 2), LEFT - 10, y, 16, MUTED, 1)
        for index, value in enumerate(values):
            middle = LEFT + slot * (index + 0.5)
            if value:
                tall = max(2, round(PLOT * value / limit))
                start = round(middle - thick / 2)
                _box(canvas, start, base - tall, start + thick, base, color, min(4, thick // 2, tall))
            if index in dates:
                _write(canvas, dates[index], middle, base + 18, 16, MUTED, 0.5)
    return png.encode(WIDTH, HEIGHT, bytes(canvas))
