"""The picture of each game as it stands. Nothing here waits, so call it in a thread.

Functions ending in `_movie` return a GIF, all others a PNG. Every amount arrives as finished text.
"""

import functools
import math

from . import gif, layout
from .canvas import GOLD, GREEN, MUTED, RED, WHITE, Canvas, colours, indexed
from .canvas import sprite as load
from .rules import blackjack as rules
from .rules import crash as flight
from .rules import mines as field
from .rules import roulette, slots

DARK = (15, 16, 34)
W, H = layout.WIDTH, layout.HEIGHT
TONES = {"won": GREEN, "lost": RED, "push": GOLD, "": WHITE}


def times(hundredths: int) -> str:
    """A multiplier, such as 2.5× or 150×."""
    return f"{hundredths / 100:,.2f}".rstrip("0").rstrip(".") + "×"


def _badge(canvas: Canvas, words: str, x: float, y: float, colour, size: float = 17, fill=DARK, room: float = 0):
    """Text in a pill, by its middle."""
    wide = max(size * 2, room) if room else len(words) * size * 0.66 + size * 1.5
    canvas.box(x - wide / 2, y - size, wide, size * 2, size, fill, 0.82)
    canvas.text(words, x, y, size, colour, "center", wide - size)


# ------------------------------------------------------------------ Blackjack

def _hand(canvas: Canvas, cards: list, x: float, y: float, room: float):
    """Cards in a row around a middle, closer together when there are many. None is face down."""
    wide = layout.CARD[0]
    step = min(wide + 8, (room - wide) / max(1, len(cards) - 1))
    left = x - (step * (len(cards) - 1) + wide) / 2
    for index, card in enumerate(cards):
        canvas.stamp(f"cards/{'back' if card is None else card}", left + index * step, y)


def blackjack(game: rules.Blackjack) -> bytes:
    canvas, count = Canvas("blackjack/table"), len(game.hands)
    dealer = game.dealer if game.over else [game.dealer[0], None]
    _hand(canvas, dealer, W / 2, 24, 420)
    shown = rules.total(game.dealer)[0] if game.over else rules.value(game.dealer[0])
    _badge(canvas, str(shown), 84, 60, WHITE, 20, room=72)
    canvas.text("Dealer", 84, 96, 15, MUTED, "center")
    room = (W - 40) / count
    for index, hand in enumerate(game.hands):
        x = 20 + room * (index + 0.5)
        active = not game.over and index == game.at
        if active and count > 1:
            canvas.box(x - room / 2 + 4, 222, room - 8, 164, 16, GOLD, 0.22)
        _hand(canvas, hand.cards, x, 232, room - 24)
        words, tone = str(hand.points), WHITE
        if game.over:
            result = game.outcome(hand)
            words = {"blackjack": "Blackjack!", "won": f"{hand.points} wins", "push": f"{hand.points} push",
                     "lost": f"{hand.points} bust" if hand.bust else f"{hand.points} loses"}[result]
            tone = TONES["won" if result == "blackjack" else result]
        elif rules.total(hand.cards)[1] and hand.points < 21:
            words = f"{hand.points - 10} or {hand.points}"
        _badge(canvas, words, x, 372, tone, 15, room=min(room - 20, 132))
    return canvas.png()


# ------------------------------------------------------------------ Slots

def _reels(reels) -> bytes:
    """The machine with its symbols, as colour numbers."""
    wide, _, _, _, pixels = indexed("slots/machine")
    scene = bytearray(pixels)
    for (x, y), reel in zip(layout.REELS, reels, strict=True):
        for row, name in enumerate(reel):
            gif.paste(scene, wide, x, y + row * layout.CELL[1], layout.CELL[0], indexed(f"slots/{name}")[4])
    return bytes(scene)


def machine(reels, lines=()) -> bytes:
    """`lines` are the numbers of those that won."""
    canvas = Canvas("slots/machine")
    canvas.data = colours(_reels(reels), indexed("slots/machine")[2])
    (wide, high), used = layout.CELL, {(reel, slots.LINES[line][reel]) for line in lines for reel in range(3)}
    for reel, (x, y) in enumerate(layout.REELS):
        for row in range(3):
            if lines and (reel, row) not in used:
                canvas.box(x, y + row * high, wide, high, 0, (30, 27, 75), 0.55)
    tones = ((124, 92, 252), (236, 72, 153), (13, 148, 136), (245, 158, 11), (37, 99, 235))
    for line in lines:
        points = [(x + wide / 2, y + high * (row + 0.5))
                  for (x, y), row in zip(layout.REELS, slots.LINES[line], strict=True)]
        (x0, y0), (x1, y1) = points[0], points[-1]
        slope = (y1 - y0) / (x1 - x0)
        points = [(x0 - 58, y0 - 58 * slope), (x1 + 58, y1 + 58 * slope)]
        canvas.stroke(points, 7, tones[line])
    return canvas.png()


@functools.lru_cache(maxsize=32)
def _blur(start: int, offset: int) -> bytes:
    """A reel in motion: three symbols and a bit, moved down by some pixels."""
    (wide, high), names = layout.CELL, list(slots.SYMBOLS)
    strip = b"".join(indexed(f"slots/{names[(start + index) % len(names)]}-fast")[4] for index in range(4))
    return strip[(high - offset) * wide:(high - offset + 3 * high) * wide]


def machine_movie(reels) -> tuple[bytes, float]:
    """The reels spin and stop one after the other. Also returns how long that takes, in seconds."""
    (wide, high), (across, down, palette, _, empty) = layout.CELL, indexed("slots/machine")
    movie = gif.Movie(across, down, palette)
    movie.add(0, 0, across, down, _reels([["seven"] * 3] * 3), 4)
    delay, stops, top = 7, (9, 14, 19), layout.REELS[0][1]
    for frame in range(stops[-1] + 2):
        # From the first reel that still moves to the right edge. Browsers slow down
        # pictures without a delay, so all reels have to be in the same one.
        moving = [reel for reel in range(3) if frame < stops[reel] + 2]
        left = layout.REELS[moving[0]][0]
        room = layout.REELS[2][0] + wide - left
        picture = bytearray(gif.cut(empty, across, left, top, room, 3 * high))
        for reel in moving:
            if frame < stops[reel]:
                # Six different pictures, so that most frames are packed once for all spins.
                strip = _blur((frame + 2 * reel) % 6, (frame % 2) * high // 2)
            else:
                strip = b"".join(indexed(f"slots/{name}")[4] for name in reels[reel])
                drop = 14 * wide if frame == stops[reel] else 0     # A little too far, then back.
                strip = strip[:drop] + strip[:len(strip) - drop]
            gif.paste(picture, room, layout.REELS[reel][0] - left, 0, wide, strip)
        movie.add(left, top, room, 3 * high, bytes(picture), delay)
    return movie.finish(), (stops[-1] + 2) * delay / 100 + 0.3


# ------------------------------------------------------------------ Roulette

def betting(bets: list[tuple[str, str]]) -> bytes:
    """The table with chips. `bets` are fields with the amount on them, in short."""
    canvas = Canvas("roulette/table")
    for spot, amount in bets:
        x, y = layout.spot(spot)
        canvas.stamp("roulette/chip", x, y, middle=True)
        canvas.box(x - 21, y + 8, 42, 18, 9, DARK, 0.9)
        canvas.text(amount, x, y + 17, 12, GOLD, "center", 36)
    return canvas.png()


def _numbers(canvas: Canvas, recent: list[int]):
    for index, number in enumerate(recent[:6]):
        fill = {"green": (22, 163, 74), "red": (220, 38, 69), "black": (58, 60, 92)}[roulette.color(number)]
        x = 432 + index * 48
        canvas.dot(x, 338, 38, fill)
        canvas.text(number, x, 338, 17, WHITE, "center")


def wheel(number: int, recent: list[int], words: str, tone: str) -> bytes:
    canvas, name = Canvas("roulette/wheel"), roulette.color(number)
    x, y = layout.on_wheel(layout.pocket(number), layout.POCKET)
    canvas.dot(x, y + 1, 20, DARK, 0.6)
    canvas.dot(x, y, 17, WHITE)
    fill = {"green": (22, 163, 74), "red": (220, 38, 69), "black": (29, 30, 51)}[name]
    canvas.dot(552, 112, 142, GOLD)
    canvas.dot(552, 112, 130, fill)
    canvas.text(number, 552, 112, 74, WHITE, "center")
    canvas.text(words, 552, 222, 30, TONES[tone], "center", 270)
    canvas.text("Last numbers", 552, 296, 14, MUTED, "center")
    _numbers(canvas, recent)
    return canvas.png()


def wheel_movie(number: int) -> tuple[bytes, float]:
    """The ball runs around the wheel, slows down and falls onto its number."""
    across, down, palette, _, scene = indexed("roulette/wheel")
    movie = gif.Movie(across, down, palette)
    movie.add(0, 0, across, down, scene, 6)
    light, dark = gif.nearest(palette, WHITE), gif.nearest(palette, DARK)
    size, frames, seconds, before = 20, 62, 0.0, None
    shape = []
    for index in range(size * size):
        away = math.hypot(index % size - 9.5, index // size - 9.5)
        shape.append(light if away < 7.6 else dark if away < 9 else None)
    for frame in range(frames + 1):
        part = frame / frames
        # Three and a half turns against the clock, slower and slower.
        angle = layout.pocket(number) + (1 - part) ** 2 * 3.5 * math.tau
        fall = max(0.0, (part - 0.62) / 0.38)
        bounce = abs(math.sin(fall * math.pi * 2.5)) * 14 * (1 - fall)
        radius = layout.TRACK + (layout.POCKET - layout.TRACK) * min(1.0, fall * 1.4) + bounce
        x, y = (round(value - size / 2) for value in layout.on_wheel(angle, radius))
        left, top = min(x, before[0]) if before else x, min(y, before[1]) if before else y
        wide = max(x, before[0] if before else x) + size - left
        high = max(y, before[1] if before else y) + size - top
        piece = bytearray(gif.cut(scene, across, left, top, wide, high))
        for index, colour in enumerate(shape):
            if colour is not None:
                piece[(y - top + index // size) * wide + x - left + index % size] = colour
        delay = 4 if part < 0.7 else 6
        movie.add(left, top, wide, high, bytes(piece), delay)
        seconds += delay / 100
        before = (x, y)
    return movie.finish(), seconds + 0.5


# ------------------------------------------------------------------ Crash

def crash(now: int, state: str, words: str, recent: list[int] = ()) -> bytes:
    """`state` is flying, saved or crashed, and `now` the multiplier that was reached."""
    canvas = Canvas("crash/space")
    (left, bottom), (wide, high) = layout.CURVE_AT, layout.CURVE
    seconds = flight.moment(max(now, 101))
    across, top = max(seconds, 6.0), max(now, 200) - 100
    points = []
    for step in range(81):
        moment = seconds * step / 80
        worth = 100 * math.exp(flight.GROWTH * moment) - 100
        points.append((left + wide * moment / across, bottom - high * 0.94 * worth / top))
    tone = {"flying": (129, 140, 248), "saved": GREEN, "crashed": RED}[state]
    for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
        for row in range(max(0, round(y1)), round(y0)):
            # Everything right of the curve at this height, down to where the curve is now.
            share = (y0 - row) / (y0 - y1) if y0 != y1 else 0
            canvas.shade(row, round(x0 + (x1 - x0) * share), round(points[-1][0]), tone, 0.2)
    canvas.stroke(points, 7, tone)
    x, y = points[-1]
    if state == "crashed":
        canvas.stamp("crash/boom", x, y, middle=True)
    else:
        slope = math.degrees(math.atan2(points[-1][0] - points[-4][0], points[-4][1] - points[-1][1]))
        canvas.stamp(f"crash/rocket{max(20, min(80, round(slope / 10) * 10))}", x, y, middle=True)
    if state == "saved":
        canvas.stamp("crash/saved", x - 92, y + 30, middle=True)
    canvas.text(times(now), 90, 92, 70, TONES["won"] if state == "saved" else RED if state == "crashed" else WHITE)
    canvas.text(words, 93, 146, 19, WHITE, room=330)
    for index, point in enumerate(recent[:7]):
        canvas.text(times(point), 90 + index * 82, 374, 15, GREEN if point >= 200 else MUTED)
    return canvas.png()


# ------------------------------------------------------------------ Mines

def _facts(canvas: Canvas, x: float, y: float, facts, room: float, step: float = 62):
    """Small words with a large value below."""
    for index, (label, value, tone) in enumerate(facts):
        canvas.text(label, x, y + index * step, 14, MUTED)
        canvas.text(value, x, y + 24 + index * step, 24, tone, room=room)


def mines(game: field.Mines, over: bool, facts) -> bytes:
    canvas = Canvas("mines/field")
    for tile in range(field.TILES):
        if tile == game.hit:
            kind = "boom"
        elif tile in game.opened:
            kind = "gem"
        else:
            kind = "closed" if not over else "bomb" if tile in game.hidden else "ghost"
        x, y = layout.TILES_AT
        canvas.stamp(f"mines/{kind}", x + tile % 5 * layout.TILE_STEP, y + tile // 5 * layout.TILE_STEP)
    _facts(canvas, 44, 126, facts, 246)
    return canvas.png()


# ------------------------------------------------------------------ Plinko

def _path(way: list[int]) -> list[tuple[float, float]]:
    """Where the ball touches something, from the top to its slot."""
    place, points = 0.0, [(layout.PEGS_AT[0], layout.PEGS_AT[1] - 30.0)]
    for row, side in enumerate(way):
        points.append((layout.PEGS_AT[0] + place * layout.PEG_STEP, layout.PEGS_AT[1] + row * layout.ROW_STEP - 13))
        place += side - 0.5
    return [*points, (layout.plinko_slot(sum(way)), layout.SLOTS_TOP - 9)]


def board(risk: str, way: list[int] | None, facts) -> bytes:
    canvas = Canvas(f"plinko/{risk}")
    if way is not None:
        points = _path(way)
        for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
            for step in range(4):
                canvas.dot(x0 + (x1 - x0) * step / 4, y0 + (y1 - y0) * step / 4, 5, GOLD, 0.55)
        x, y = points[-1]
        canvas.box(x - 18, layout.SLOTS_TOP - 3, 36, 40, 10, GOLD, 0.45)
        canvas.stamp("plinko/ball", x, y, middle=True)
    _facts(canvas, 508, 60, facts, 172, 76)
    return canvas.png()


def board_movie(risk: str, way: list[int]) -> tuple[bytes, float]:
    """The ball hops from peg to peg."""
    across, down, palette, _, scene = indexed(f"plinko/{risk}")
    movie = gif.Movie(across, down, palette)
    movie.add(0, 0, across, down, scene, 6)
    ball = load("plinko/ball")
    shape = {}
    for row, (runs, edges) in enumerate(ball.rows):
        for column in (*(c for run in runs for c in range(*run)), *(c for c, value in edges if value > 127)):
            at = (row * ball.width + column) * 3
            shape[column, row] = gif.nearest(palette, ball.rgb[at:at + 3])
    points, before, size, delay, frames = _path(way), None, ball.width, 4, 0
    for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
        for step in range(1, 5):
            part = step / 4
            # Up a little after each peg, then faster and faster down.
            x = round(x0 + (x1 - x0) * part - size / 2)
            y = round(y0 + (y1 - y0) * part - 9 * math.sin(part * math.pi) * (1 - part) * 1.6 - size / 2)
            left, top = (min(x, before[0]), min(y, before[1])) if before else (x, y)
            wide = (max(x, before[0]) if before else x) + size - left
            high = (max(y, before[1]) if before else y) + size - top
            piece = bytearray(gif.cut(scene, across, left, top, wide, high))
            for (column, row), colour in shape.items():
                piece[(y - top + row) * wide + x - left + column] = colour
            movie.add(left, top, wide, high, bytes(piece), delay)
            before, frames = (x, y), frames + 1
    return movie.finish(), frames * delay / 100 + 0.4


# ------------------------------------------------------------------ Higher or Lower

def higher_lower(game, over: bool, higher: str, lower: str, words: str) -> bytes:
    canvas = Canvas("higherlower/table")
    wide, high = layout.BIG_CARD
    for index, card in reversed(list(enumerate(game.cards[-7:-1][::-1]))):
        canvas.stamp(f"cards/{card}", 284 - 52 * index, 300 + index * 4, dim=0.12 * index)
    canvas.stamp(f"bigcards/{game.card}", W / 2 - wide / 2, 54)
    if game.lost:
        canvas.box(W / 2 - wide / 2, 54, wide, high, 16, (225, 29, 72), 0.35)
    if not over:
        canvas.text(higher, 144, 208, 22, GREEN if higher != "–" else MUTED, "center", 150)
        canvas.text(lower, 576, 208, 22, GREEN if lower != "–" else MUTED, "center", 150)
    canvas.box(400, 306, 292, 72, 20, DARK, 0.55)
    canvas.text("Your bet is worth" if not over else "Result", 420, 326, 13, MUTED)
    tone = RED if game.lost else GREEN if over and game.worth >= 100 else GOLD
    canvas.text(words, 420, 354, 24, tone, room=252)
    return canvas.png()


# ------------------------------------------------------------------ Connect 4 and Rock Paper Scissors

def connect4(game) -> bytes:
    canvas, step = Canvas("connect4/board"), layout.HOLE_STEP
    left, bottom = layout.HOLES_AT
    for column, discs in enumerate(game.columns):
        for row, player in enumerate(discs):
            x, y = left + column * step, bottom - row * step
            dull = game.line and (column, row) not in game.line
            canvas.stamp(f"connect4/disc{player}", x, y, middle=True, dim=0.55 if dull else 0)
            if game.line and not dull or not game.line and game.last == (column, row):
                canvas.stamp("connect4/ring", x, y, middle=True)
    for column in range(7):
        canvas.text(column + 1, left + column * step, 11, 13, WHITE, "center")
    return canvas.png()


def hands(shown: tuple[str | None, str | None], scores: tuple[int, int], needed: int, won: int | None) -> bytes:
    """The hands of both players, or a question mark for whoever is still choosing."""
    canvas = Canvas("rps/stage")
    for side, ((x, y), hand) in enumerate(zip(layout.HANDS_AT, shown, strict=True)):
        if won == side:
            canvas.dot(x, y, 220, GOLD, 0.25)
        name = f"rps/{hand}{side}" if hand else "rps/hidden"
        canvas.stamp(name, x, y, middle=True, dim=0.45 if won is not None and won != side else 0)
        if needed > 1:
            for index in range(needed):
                place = x + (index - (needed - 1) / 2) * 34
                canvas.dot(place, 350, 24, WHITE, 0.25)
                if index < scores[side]:
                    canvas.dot(place, 350, 18, GOLD)
    return canvas.png()
