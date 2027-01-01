#!/usr/bin/env python3
# ruff: noqa: E501 (a shape is easier to read in one line)
"""Draw the pictures of the Games plugin, games/assets, from the shapes in this file.

Only needed to change how the games look. Every shape here was made for this plugin.

    pip install playwright pillow && playwright install chromium
    python scripts/draw_games.py                 # everything, and the logos in games/page.html
    python scripts/draw_games.py logos covers    # only some parts
    python scripts/draw_games.py --chromium /path/to/chromium
"""

import argparse
import base64
import io
import math
import re
import sys
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from games import layout  # noqa: E402
from games.rules import cards, connect4, plinko, roulette, slots  # noqa: E402

ASSETS = REPO_ROOT / "games" / "assets"
PAGE = REPO_ROOT / "games" / "page.html"
W, H = layout.WIDTH, layout.HEIGHT

NIGHT, DEEP, PANEL, EDGE = "#171830", "#0f1022", "#23254a", "#3a3d73"
WHITE, GOLD, AMBER, RED, CORAL = "#ffffff", "#ffd166", "#f59e0b", "#e11d48", "#ff5d73"
MINT, TEAL, SKY, BLUE, VIOLET, PINK, INK = (
    "#34d399", "#0d9488", "#38bdf8", "#2563eb", "#7c5cfc", "#ec4899", "#1b1c36",
)
# Each game's own two colours.
COLOURS = {
    "blackjack": ("#10b981", "#065f46"), "slots": ("#f43f8e", "#86198f"), "roulette": ("#f43f5e", "#881337"),
    "crash": ("#6366f1", "#312e81"), "mines": ("#a3c93a", "#3f5f14"), "plinko": ("#22d3ee", "#155e75"),
    "higherlower": ("#fbbf24", "#b45309"), "rps": ("#fb7185", "#9f1239"), "connect4": ("#3b82f6", "#1e3a8a"),
    "trivia": ("#a78bfa", "#5b21b6"), "lobby": ("#818cf8", "#3730a3"),
}
NAMES = {
    "blackjack": "Blackjack", "slots": "Slots", "roulette": "Roulette", "crash": "Crash", "mines": "Mines",
    "plinko": "Plinko", "higherlower": "Higher or Lower", "rps": "Rock Paper Scissors", "connect4": "Connect 4",
    "trivia": "Trivia",
}
LINES = {
    "blackjack": "Get closer to 21 than the dealer", "slots": "Three reels, five lines",
    "roulette": "Place your chips, spin the wheel", "crash": "Get out before the rocket explodes",
    "mines": "Find the gems, avoid the bombs", "plinko": "Drop the ball, hope for the edge",
    "higherlower": "Guess the next card", "rps": "Best hands win", "connect4": "Four in a row wins",
    "trivia": "Who knows the answer first?", "lobby": "Pick a game and have fun",
}

# ------------------------------------------------------------------- shapes, each in a box of 100 by 100

SUITS = {
    0: ('<path d="M50 4C52 18 92 38 92 64c0 15-12 22-23 20-7-1-12-5-15-10 1 10 4 17 11 22H35c7-5 10-12 11-22-3 5-8 9-15 '
        '10C20 86 8 79 8 64 8 38 48 18 50 4Z"/>'),
    1: ('<path d="M50 93C22 70 6 52 6 33 6 17 18 8 30 8c9 0 17 5 20 14C53 13 61 8 70 8c12 0 24 9 24 25 0 19-16 37-44 '
        '60Z"/>'),
    2: ('<circle cx="50" cy="27" r="21"/><circle cx="27" cy="58" r="21"/><circle cx="73" cy="58" r="21"/>'
        '<path d="M44 48h12c0 24 2 38 10 48H34c8-10 10-24 10-48Z"/>'),
    3: '<path d="M50 4C60 22 72 37 88 50 72 63 60 78 50 96 40 78 28 63 12 50 28 37 40 22 50 4Z"/>',
}


def at(shape: str, x: float, y: float, size: float = 100, turn: float = 0, extra: str = "") -> str:
    """A shape in its box of 100, moved to a middle, in another size."""
    return f'<g transform="translate({x} {y}) rotate({turn}) scale({size / 100}) translate(-50 -50)" {extra}>{shape}</g>'


def suit(index: int, x: float, y: float, size: float, fill: str | None = None, turn: float = 0) -> str:
    return at(SUITS[index], x, y, size, turn, f'fill="{fill or (INK if index % 2 == 0 else RED)}"')


def text(words: str, x: float, y: float, size: float, fill: str = WHITE, anchor: str = "middle",
         font: str = "Poppins", extra: str = "") -> str:
    return (f'<text x="{x}" y="{y}" font-family="{font}" font-size="{size}" font-weight="700" fill="{fill}" '
            f'text-anchor="{anchor}" {extra}>{words}</text>')


def gradient(name: str, one: str, two: str, turn: int = 90) -> str:
    return (f'<linearGradient id="{name}" gradientTransform="rotate({turn} .5 .5)"><stop stop-color="{one}"/>'
            f'<stop offset="1" stop-color="{two}"/></linearGradient>')


def glow(name: str, colour: str, strength: float = .55) -> str:
    return (f'<radialGradient id="{name}"><stop stop-color="{colour}" stop-opacity="{strength}"/>'
            f'<stop offset="1" stop-color="{colour}" stop-opacity="0"/></radialGradient>')


def star(x: float, y: float, outer: float, inner: float, points: int = 5, **extra) -> str:
    places = []
    for index in range(points * 2):
        radius, angle = (outer, inner)[index % 2], math.pi * index / points
        places.append(f"{x + math.sin(angle) * radius:.1f},{y - math.cos(angle) * radius:.1f}")
    more = " ".join(f'{key.replace("_", "-")}="{value}"' for key, value in extra.items())
    return f'<polygon points="{" ".join(places)}" {more}/>'


def card_shape(card: int, wide: float = 100, high: float = 141) -> str:
    """A card with its rank in two corners and its suit in the middle, at 0, 0."""
    rank, index, colour = cards.RANKS[card % 13], card // 13, INK if card // 13 % 2 == 0 else RED
    unit = wide / 100
    parts = [f'<rect x="1" y="1" width="{wide - 2}" height="{high - 2}" rx="{11 * unit}" fill="#fdfcf7" '
             f'stroke="#c9c7d8" stroke-width="{1.5 * unit}"/>']
    corner = (text(rank, 17 * unit, 27 * unit, 25 * unit, colour, extra=f'letter-spacing="{-2 * unit}"')
              + suit(index, 17 * unit, 42 * unit, 18 * unit))
    parts += [corner, f'<g transform="rotate(180 {wide / 2} {high / 2})">{corner}</g>']
    if rank in "JQK":
        parts.append(f'<rect x="{31 * unit}" y="{29 * unit}" width="{38 * unit}" height="{high - 58 * unit}" '
                     f'rx="{8 * unit}" fill="{colour}" opacity=".09"/>')
        crown = {"J": '<path d="M14 72 20 34 50 56 80 34 86 72Z"/><circle cx="20" cy="28" r="8"/><circle cx="80" cy="28" r="8"/>',
                 "Q": '<path d="M12 74 8 34 32 52 50 22 68 52 92 34 88 74Z"/><circle cx="50" cy="15" r="8"/>'
                      '<circle cx="7" cy="27" r="7"/><circle cx="93" cy="27" r="7"/>',
                 "K": '<path d="M10 76V34L30 52 50 18 70 52 90 34V76Z"/><rect x="45" y="0" width="10" height="26" rx="3"/>'
                      '<rect x="38" y="6" width="24" height="9" rx="3"/>'}[rank]
        parts.append(at(crown, wide / 2, high / 2 - 17 * unit, 32 * unit, extra=f'fill="{GOLD}" stroke="{AMBER}" '
                        'stroke-width="5" stroke-linejoin="round"'))
        parts.append(suit(index, wide / 2, high / 2 + 17 * unit, 32 * unit))
    else:
        parts.append(suit(index, wide / 2, high / 2, (58 if rank == "A" else 46) * unit))
    return "".join(parts)


def back_shape(wide: float, high: float) -> str:
    unit = wide / 100
    grid = "".join(
        f'<path d="M{x} {y - 7 * unit}l{6 * unit} {7 * unit}-{6 * unit} {7 * unit}-{6 * unit}-{7 * unit}Z" fill="#a5b4fc" '
        f'opacity="{.55 if (row + column) % 2 else .25}"/>'
        for row, y in enumerate(range(round(20 * unit), round(high - 10 * unit), round(16 * unit)))
        for column, x in enumerate(range(round(18 * unit), round(wide - 10 * unit), round(16 * unit)))
    )
    return (f'<rect x="1" y="1" width="{wide - 2}" height="{high - 2}" rx="{11 * unit}" fill="#fdfcf7" stroke="#c9c7d8"/>'
            f'<rect x="{7 * unit}" y="{7 * unit}" width="{wide - 14 * unit}" height="{high - 14 * unit}" rx="{7 * unit}" '
            f'fill="#4338ca"/>{grid}<circle cx="{wide / 2}" cy="{high / 2}" r="{19 * unit}" fill="#4338ca" '
            f'stroke="#c7d2fe" stroke-width="{2.5 * unit}"/>'
            + star(wide / 2, high / 2, 12 * unit, 5 * unit, fill=GOLD))


GEM = ('<path d="M26 16h48l22 26-46 46L4 42Z" fill="#22d3ee"/><path d="M26 16 34 42H4Z" fill="#67e8f9"/>'
       '<path d="M74 16 66 42h30Z" fill="#0891b2"/><path d="M26 16h48L66 42H34Z" fill="#a5f3fc"/>'
       '<path d="M34 42h32L50 88Z" fill="#06b6d4"/><path d="M4 42h30l16 46Z" fill="#0ea5e9"/>'
       '<path d="M96 42H66L50 88Z" fill="#0e7490"/><path d="M33 22h14l-5 12H30Z" fill="#fff" opacity=".7"/>')
BOMB = ('<path d="M62 30c4-14 14-18 24-12" fill="none" stroke="#d6a56a" stroke-width="6" stroke-linecap="round"/>'
        '<circle cx="46" cy="58" r="36" fill="#262842"/><circle cx="46" cy="58" r="36" fill="none" stroke="#4a4d78" '
        'stroke-width="4"/><rect x="50" y="18" width="22" height="16" rx="4" fill="#4a4d78" transform="rotate(28 61 26)"/>'
        '<path d="M24 52c2-10 8-16 17-18" fill="none" stroke="#fff" stroke-width="6" stroke-linecap="round" opacity=".55"/>'
        + star(87, 18, 14, 6, 8, fill=GOLD) + star(87, 18, 7, 4, 8, fill=WHITE))
ROCKET = ('<path d="M38 74c-4 10-2 18 12 26 14-8 16-16 12-26Z" fill="#f97316"/>'
          '<path d="M43 74c-2 7 0 12 7 17 7-5 9-10 7-17Z" fill="#fde047"/>'
          '<path d="M30 50C18 56 13 66 14 82l18-10ZM70 50c12 6 17 16 16 32L68 72Z" fill="#f43f5e"/>'
          '<path d="M50 2C66 14 72 32 72 48c0 12-3 20-7 28H35c-4-8-7-16-7-28C28 32 34 14 50 2Z" fill="#f8fafc"/>'
          '<path d="M50 2c16 12 22 30 22 46 0 12-3 20-7 28H54c8-24 8-52-4-74Z" fill="#cbd5e1"/>'
          '<path d="M50 2c8 6 13 14 17 22H33C37 16 42 8 50 2Z" fill="#f43f5e"/>'
          '<circle cx="50" cy="44" r="11" fill="#1e3a8a"/><circle cx="50" cy="44" r="11" fill="none" stroke="#94a3b8" '
          'stroke-width="4"/><path d="M44 42c1-3 3-5 6-5" stroke="#fff" stroke-width="2.5" fill="none" stroke-linecap="round"/>')
SYMBOLS = {
    "star": (star(50, 53, 47, 22, fill=AMBER, stroke=AMBER, stroke_width=8, stroke_linejoin="round")
             + star(50, 52, 42, 20, fill=GOLD, stroke=GOLD, stroke_width=5, stroke_linejoin="round")
             + star(50, 52, 22, 10, fill="#fff3c4")),
    "seven": ('<path d="M14 10h72v20C66 48 58 66 57 92H30c1-26 9-44 26-60H30v10H14Z" fill="#9f1239" '
              'stroke="#9f1239" stroke-width="6" stroke-linejoin="round"/>'
              '<path d="M14 8h72v20C66 46 58 64 57 88H32c1-24 9-42 26-58H28v10H14Z" fill="#fb3b5e"/>'
              '<path d="M18 12h64v5H18Z" fill="#fff" opacity=".5"/>'),
    "gem": GEM,
    "bell": ('<circle cx="50" cy="86" r="10" fill="#b45309"/><path d="M50 8c20 0 27 16 27 34 0 20 5 28 13 36H10c8-8 '
             '13-16 13-36C23 24 30 8 50 8Z" fill="#fbbf24"/><path d="M50 8c20 0 27 16 27 34 0 20 5 28 13 36H58c8-30 6-52-8-70Z" '
             'fill="#f59e0b"/><rect x="6" y="74" width="88" height="10" rx="5" fill="#fcd34d"/>'
             '<path d="M33 40c0-10 4-17 10-20" stroke="#fff" stroke-width="5" stroke-linecap="round" fill="none" opacity=".7"/>'),
    "clover": "".join(
        f'<g transform="rotate({turn} 50 46)"><path d="M50 46C30 36 30 12 42 9c5-1 8 3 8 7 0-4 3-8 8-7 12 3 12 27-8 37Z" '
        f'fill="{fill}"/></g>' for turn, fill in ((45, "#22c55e"), (135, "#16a34a"), (225, "#22c55e"), (315, "#4ade80"))
    ) + '<path d="M50 48c2 18 8 30 20 42" stroke="#15803d" stroke-width="7" stroke-linecap="round" fill="none"/>',
    "lemon": ('<path d="M8 62c-4-6 0-10 5-14C22 24 42 14 62 20c8-2 14-8 22-6 6 2 4 8 4 14 8 20-2 42-24 54-18 10-38 4-46-8-4 '
              '0-8-4-10-12Z" fill="#facc15"/><path d="M88 28c8 20-2 42-24 54-18 10-38 4-46-8 30 8 58-8 70-46Z" '
              'fill="#eab308"/><path d="M26 46c5-9 13-15 23-17" stroke="#fff" stroke-width="6" stroke-linecap="round" '
              'fill="none" opacity=".75"/>'),
    "cherry": ('<path d="M30 62C32 38 48 20 74 12M70 66C70 44 70 28 74 12" stroke="#65a30d" stroke-width="5" fill="none" '
               'stroke-linecap="round"/><path d="M74 12c-16-10-32-8-42 4 14 8 30 8 42-4Z" fill="#84cc16"/>'
               '<circle cx="29" cy="70" r="21" fill="#e11d48"/><circle cx="71" cy="73" r="21" fill="#be123c"/>'
               '<path d="M18 66c1-5 4-8 9-9M60 69c1-5 4-8 9-9" stroke="#fff" stroke-width="5" stroke-linecap="round" '
               'fill="none" opacity=".7"/>'),
}


def hand_shape(kind: str) -> str:
    """A hand that reaches in from the left."""
    skin, line = "#ffcf9f", "#8a4b2a"
    pen = f'fill="{skin}" stroke="{line}" stroke-width="3.5" stroke-linejoin="round" stroke-linecap="round"'
    sleeve = (f'<path d="M-4 36h20v36H-4Z" fill="#6366f1" stroke="{INK}" stroke-width="3.5"/>'
              f'<rect x="13" y="32" width="11" height="44" rx="5" fill="#fff" stroke="{INK}" stroke-width="3.5"/>')

    def finger(x, y, long, turn, thick=13):
        return f'<rect x="{x}" y="{y - thick / 2}" width="{long}" height="{thick}" rx="{thick / 2}" ' \
               f'transform="rotate({turn} {x} {y})" {pen}/>'

    if kind == "rock":
        return (sleeve + f'<path d="M22 38c8-8 20-10 34-8 20 2 28 10 28 25s-10 24-30 24c-14 0-24-2-32-9Z" {pen}/>'
                + "".join(finger(56, y, 27, 0, 12) for y in (37, 48.5, 60, 71))
                + f'<path d="M36 30c10-6 22-4 28 2 5 6 2 14-6 14-8 1-12 2-18 6" {pen}/>')
    if kind == "paper":
        return (sleeve + finger(56, 34, 38, -10) + finger(58, 46, 41, -2) + finger(58, 58, 39, 5)
                + finger(54, 70, 32, 13, 12) + finger(38, 36, 30, -58, 13)
                + f'<path d="M22 40c8-8 20-12 36-10 6 1 8 8 8 22 0 16-4 24-14 25-14 1-24-1-30-8Z" {pen}/>'
                + f'<path d="M58 32c5 1 7 8 7 20 0 13-3 20-8 23" fill="none" stroke="{skin}" stroke-width="8"/>')
    return (sleeve + finger(52, 42, 44, -17) + finger(54, 56, 44, 10)
            + f'<path d="M22 40c8-8 18-11 32-9 8 1 11 9 11 20 0 16-5 26-15 27-13 1-22-2-28-9Z" {pen}/>'
            + f'<path d="M56 36c5 3 6 9 6 15 0 5-1 9-3 12" fill="none" stroke="{skin}" stroke-width="8"/>'
            + finger(44, 72, 20, -12, 12) + finger(40, 62, 24, -4, 12)
            + f'<path d="M34 46c8-2 14 2 18 8" fill="none" stroke="{line}" stroke-width="3.5" stroke-linecap="round"/>')


def wheel_shape(size: float, numbers: bool = True) -> str:
    """The roulette wheel in a box of 100, the zero at the top."""
    parts = ['<circle cx="50" cy="50" r="50" fill="#5b3413"/><circle cx="50" cy="50" r="49" fill="none" stroke="#d9a441" '
             'stroke-width="1.2"/><circle cx="50" cy="50" r="42" fill="#3d210b"/>']
    step = 360 / len(roulette.WHEEL)
    for index, number in enumerate(roulette.WHEEL):
        half = math.radians(step / 2)
        x, y = math.sin(half) * 41, math.cos(half) * 41
        fill = {"green": "#16a34a", "red": "#dc2645", "black": "#1d1e33"}[roulette.color(number)]
        label = text(str(number), 50, 17.5, 5.2, extra='letter-spacing="-.2"') if numbers else ""
        parts.append(f'<g transform="rotate({index * step} 50 50)"><path d="M50 50 {50 - x:.3f} {50 - y:.3f}A41 41 0 0 1 '
                     f'{50 + x:.3f} {50 - y:.3f}Z" fill="{fill}" stroke="#d9a441" stroke-width=".35"/>{label}</g>')
    parts.append('<circle cx="50" cy="50" r="28.5" fill="none" stroke="#d9a441" stroke-width=".7"/>'
                 '<circle cx="50" cy="50" r="23" fill="#5b3413" stroke="#d9a441" stroke-width=".8"/>'
                 '<circle cx="50" cy="50" r="17" fill="#744518"/>')
    for turn in range(0, 360, 45):
        parts.append(f'<g transform="rotate({turn} 50 50)"><path d="M50 50 48.6 32h2.8Z" fill="#f0c463"/>'
                     '<circle cx="50" cy="31.5" r="2" fill="#f0c463"/></g>')
    parts.append('<circle cx="50" cy="50" r="6" fill="#f0c463"/><circle cx="50" cy="50" r="3" fill="#fff3c4"/>')
    return "".join(parts)


CHIP = ('<circle cx="50" cy="50" r="47" fill="{0}"/>' + "".join(
    f'<rect x="42" y="2" width="16" height="17" fill="#fff" transform="rotate({turn} 50 50)"/>'
    for turn in range(0, 360, 45)) + '<circle cx="50" cy="50" r="31" fill="{0}" stroke="#fff" stroke-width="4"/>'
    '<circle cx="50" cy="50" r="47" fill="none" stroke="#0f1022" stroke-opacity=".35" stroke-width="4"/>')


def chip(x, y, size, colour=VIOLET, turn=12) -> str:
    return at(CHIP.replace("{0}", colour) + star(50, 51, 18, 8, fill=WHITE), x, y, size, turn)


def disc(x, y, size, one, two) -> str:
    return (f'<circle cx="{x}" cy="{y}" r="{size / 2}" fill="{two}"/><circle cx="{x}" cy="{y - size * .03}" '
            f'r="{size * .44}" fill="{one}"/><circle cx="{x}" cy="{y}" r="{size * .29}" fill="none" stroke="{two}" '
            f'stroke-width="{size * .06}"/>')


RED_DISC, GOLD_DISC = ("#ff5d73", "#be123c"), ("#ffd166", "#d97706")


def arrow(colour: str) -> str:
    return f'<path d="M50 6 90 52H66V94H34V52H10Z" fill="{colour}" stroke="{colour}" stroke-width="6" stroke-linejoin="round"/>'


# ------------------------------------------------------------------------- logos, in a box of 100

def emblem(game: str) -> str:
    """What is on a logo, without its background."""
    match game:
        case "blackjack":
            return (f'<g transform="translate(20 23) rotate(-13 20 28) scale(.4)">{card_shape(11 + 26)}</g>'
                    f'<g transform="translate(42 20) rotate(11 20 28) scale(.43)">{card_shape(0)}</g>')
        case "slots":
            return ('<rect x="14" y="27" width="66" height="48" rx="9" fill="#fde68a"/><rect x="18" y="31" width="58" height="40" '
                    'rx="6" fill="#fffdf5"/><path d="M37.5 31v40M56.5 31v40" stroke="#e5d9b0" stroke-width="1.6"/>'
                    + "".join(at(SYMBOLS["seven"], x, 51, 17) for x in (28, 47, 66))
                    + '<path d="M80 54h6V34" stroke="#fde68a" stroke-width="5" stroke-linecap="round" stroke-linejoin="round" '
                      'fill="none"/><circle cx="86" cy="29" r="6.5" fill="#fff"/>')
        case "roulette":
            return at(wheel_shape(100, False), 50, 50, 72) + '<circle cx="62" cy="25" r="4.5" fill="#fff"/>'
        case "crash":
            return ('<path d="M14 82C40 80 58 66 66 44" stroke="#a5b4fc" stroke-width="5" stroke-linecap="round" fill="none" '
                    'stroke-dasharray="1 9"/>' + at(ROCKET, 58, 44, 62, 35)
                    + star(24, 28, 5, 2, 4, fill="#fff") + star(82, 72, 4, 1.6, 4, fill="#fff"))
        case "mines":
            return at(BOMB, 50, 51, 70)
        case "plinko":
            pegs = "".join(f'<circle cx="{50 + (place - row / 2) * 15:.1f}" cy="{27 + row * 13}" r="3.6" fill="#ecfeff"/>'
                           for row in range(1, 5) for place in range(row + 1))
            return (pegs + '<circle cx="57.5" cy="21" r="8.5" fill="#fbbf24"/><circle cx="55" cy="18.5" r="2.6" fill="#fff" '
                    'opacity=".8"/>' + "".join(f'<rect x="{14 + i * 15}" y="85" width="12" height="5" rx="2.5" '
                    f'fill="{("#f43f5e", "#f59e0b", "#fde047", "#f59e0b", "#f43f5e")[i]}"/>' for i in range(5)))
        case "higherlower":
            return (f'<g transform="translate(15 22) rotate(-6 20 28) scale(.41)">{card_shape(6 + 13)}</g>'
                    + at(arrow("#16a34a"), 73, 35, 27) + at(arrow("#dc2626"), 73, 67, 27, 180))
        case "rps":
            return at(hand_shape("scissors"), 52, 47, 76, -12)
        case "connect4":
            filled = {(0, 2): 1, (1, 2): 0, (1, 1): 0, (2, 2): 1, (2, 1): 1, (2, 0): 0, (0, 1): 0}
            holes = "".join(
                disc(28 + column * 22, 28 + row * 22, 18, *(GOLD_DISC if filled[column, row] else RED_DISC))
                if (column, row) in filled else
                f'<circle cx="{28 + column * 22}" cy="{28 + row * 22}" r="9" fill="#172554"/>'
                for column in range(3) for row in range(3))
            return f'<rect x="14" y="14" width="72" height="72" rx="12" fill="#60a5fa"/>{holes}'
        case "trivia":
            return ('<path d="M50 14c-19 0-31 14-31 30 0 11 6 18 11 24 3 4 5 7 5 11h30c0-4 2-7 5-11 5-6 11-13 11-24 0-16-12-30-31-30Z" '
                    'fill="#fde047"/><path d="M50 14c19 0 31 14 31 30 0 11-6 18-11 24-3 4-5 7-5 11H55c20-18 20-46-5-65Z" '
                    'fill="#facc15"/><rect x="36" y="82" width="28" height="5" rx="2.5" fill="#ede9fe"/><rect x="40" y="89" width="20" '
                    'height="5" rx="2.5" fill="#ede9fe"/>' + text("?", 50, 62, 46, "#5b21b6"))
    # The lobby: a controller.
    return ('<path d="M30 30h40c14 0 21 14 23 34 1 12-11 16-18 7l-6-8H31l-6 8c-7 9-19 5-18-7 2-20 9-34 23-34Z" fill="#fff"/>'
            '<path d="M29 39v14M22 46h14" stroke="#4338ca" stroke-width="5.5" stroke-linecap="round"/>'
            '<circle cx="66" cy="50" r="4.5" fill="#f43f5e"/><circle cx="76" cy="42" r="4.5" fill="#f59e0b"/>')


def logo(game: str) -> str:
    """A logo with its rounded background, in a box of 100."""
    one, two = COLOURS[game]
    return (f'<defs>{gradient("b-" + game, one, two, 60)}</defs><rect width="100" height="100" rx="23" fill="url(#b-{game})"/>'
            f'<path d="M0 23C0 10 10 0 23 0h54c13 0 23 10 23 23v10C70 22 30 24 0 44Z" fill="#fff" opacity=".13"/>{emblem(game)}')


# ------------------------------------------------------------------------ covers and backgrounds

def sky(seed: int, wide: int, high: int, amount: int = 46) -> str:
    """Small lights, always in the same places."""
    parts, value = [], seed
    for _ in range(amount):
        value = (value * 1103515245 + 12345) % 2**31
        x, y = value % wide, value // 997 % high
        parts.append(f'<circle cx="{x}" cy="{y}" r="{.7 + value // 7 % 3 * .5}" fill="#fff" '
                     f'opacity="{.15 + value // 13 % 5 * .1:.2f}"/>')
    return "".join(parts)


def cover(game: str) -> str:
    (wide, high), (one, two) = layout.COVER, COLOURS[game]
    scene = {
        "blackjack": "".join(f'<g transform="translate({480 + i * 52} {46 - abs(i - 1.5) * -7}) rotate({-16 + i * 11} 50 70) '
                             f'scale(.95)">{card_shape(card)}</g>' for i, card in enumerate((9, 12 + 13, 10 + 39, 0))),
        "slots": "".join(f'<rect x="{442 + i * 86}" y="52" width="78" height="112" rx="12" fill="#fffdf5"/>'
                         + at(SYMBOLS[name], 481 + i * 86, 108, 58) for i, name in enumerate(("cherry", "seven", "star"))),
        "roulette": at(wheel_shape(100), 590, 128, 290, 20) + chip(440, 168, 54) + chip(472, 182, 54, CORAL, 30),
        "crash": ('<path d="M400 205C520 200 590 160 632 92" stroke="#a5b4fc" stroke-width="7" fill="none" '
                  'stroke-linecap="round"/><path d="M400 205C520 200 590 160 632 92V220H400Z" fill="#a5b4fc" opacity=".16"/>'
                  + at(ROCKET, 650, 66, 118, 32)),
        "mines": "".join(f'<rect x="{436 + (i % 3) * 84}" y="{22 + i // 3 * 84}" width="76" height="76" rx="14" '
                         f'fill="{"#334155" if i in (1, 3) else "#0f172a"}"/>'
                         + ("" if i in (1, 3) else at(BOMB if i == 4 else GEM, 474 + (i % 3) * 84, 61 + i // 3 * 84, 50))
                         for i in range(6)),
        "plinko": ("".join(f'<circle cx="{560 + (place - row / 2) * 34}" cy="{20 + row * 28}" r="6" fill="#ecfeff" opacity=".9"/>'
                           for row in range(1, 7) for place in range(row + 2) if 420 < 560 + (place - row / 2) * 34)
                   + '<circle cx="585" cy="32" r="15" fill="#fbbf24"/><circle cx="580" cy="27" r="4.5" fill="#fff" opacity=".8"/>'),
        "higherlower": (f'<g transform="translate(470 34) rotate(-7 52 74) scale(1.05)">{card_shape(7 + 13)}</g>'
                        f'<g transform="translate(560 36) rotate(7 52 74) scale(1.05)">{back_shape(100, 141)}</g>'
                        + at(arrow("#22c55e"), 440, 70, 48) + at(arrow("#ef4444"), 440, 142, 48, 180)),
        "rps": (at(hand_shape("rock"), 452, 128, 128, -6)
                + f'<g transform="translate(1130 0) scale(-1 1)">{at(hand_shape("scissors"), 492, 118, 138, -8)}</g>'),
        "connect4": ('<rect x="436" y="18" width="252" height="220" rx="20" fill="#60a5fa"/>' + "".join(
            disc(466 + c * 48, 48 + r * 48, 40, *(GOLD_DISC if (c, r) in ((0, 3), (1, 2), (2, 1), (3, 0)) else RED_DISC))
            if (c, r) in ((0, 3), (1, 2), (2, 1), (3, 0), (1, 3), (2, 3), (2, 2), (3, 3), (3, 2), (3, 1)) else
            f'<circle cx="{466 + c * 48}" cy="{48 + r * 48}" r="20" fill="#172554"/>' for c in range(5) for r in range(4))),
        "trivia": (at(f'<circle cx="50" cy="50" r="48" fill="#fff" opacity=".12"/>{text("?", 50, 76, 78, "#fde047")}', 585, 110, 190)
                   + text("?", 462, 92, 70, "#ddd6fe", extra='transform="rotate(-16 462 80)" opacity=".7"')
                   + text("!", 690, 190, 70, "#ddd6fe", extra='transform="rotate(14 690 180)" opacity=".7"')),
        "lobby": "".join(at(logo(name), 408 + i % 5 * 66, 76 + i // 5 * 66, 56) for i, name in enumerate(NAMES)),
    }[game]
    title = {"lobby": "Games"}.get(game, NAMES.get(game))
    size = 50 if len(title) < 11 else 38 if len(title) < 16 else 30
    return (f'<defs>{gradient("sky", one, two, 20)}{glow("light", WHITE, .28)}</defs><rect width="{wide}" height="{high}" '
            f'fill="url(#sky)"/><circle cx="570" cy="100" r="250" fill="url(#light)"/>{sky(len(game) * 77 + 5, wide, high, 30)}'
            f'{scene}<g transform="translate(36 34) scale(.74)">{logo(game)}</g>'
            + text(title, 36, 157, size, anchor="start") + text(LINES[game], 37, 186, 17, WHITE, "start", extra='opacity=".82"'))


def felt() -> str:
    return (f'<defs><radialGradient id="felt" cy=".35" r=".8"><stop stop-color="#14805f"/><stop offset="1" stop-color="#07382d"/>'
            f'</radialGradient><path id="arc" d="M70 157Q360 245 650 157"/></defs><rect width="{W}" height="{H}" fill="#3d210b"/>'
            f'<rect x="9" y="9" width="{W - 18}" height="{H - 18}" rx="26" fill="url(#felt)" stroke="#d9a441" stroke-width="2"/>'
            '<path d="M70 151Q360 239 650 151" fill="none" stroke="#fff" stroke-opacity=".13" stroke-width="30"/>'
            '<text font-family="Poppins" font-size="16" font-weight="700" fill="#ffd166" letter-spacing="2.5" text-anchor="middle">'
            '<textPath href="#arc" startOffset="50%">BLACKJACK PAYS 3 TO 2 · DEALER STANDS ON 17</textPath></text>')


def high_table() -> str:
    (wide, high) = layout.BIG_CARD
    return (f'<defs>{gradient("t", "#b45309", "#451a03", 50)}{glow("l", GOLD, .4)}</defs><rect width="{W}" height="{H}" fill="url(#t)"/>'
            f'<circle cx="360" cy="170" r="300" fill="url(#l)"/>{sky(9, W, H, 30)}'
            f'<rect x="{360 - wide / 2 - 12}" y="42" width="{wide + 24}" height="{high + 24}" rx="26" fill="#000" opacity=".25"/>'
            + "".join(f'<g transform="translate({x} 40)"><rect width="164" height="200" rx="20" fill="#000" opacity=".28"/>'
                      f'{at(arrow(colour), 82, 64, 70, turn)}{text(name, 82, 136, 19)}</g>'
                      for x, name, colour, turn in ((62, "HIGHER", "#22c55e", 0), (494, "LOWER", "#ef4444", 180))))


def machine() -> str:
    (wide, high), left = layout.CELL, layout.REELS[0][0]
    bulbs = "".join(f'<circle cx="{x}" cy="{y}" r="5" fill="{GOLD if (x + y) % 3 else "#fff7d6"}"/>'
                    for x in range(38, 470, 24) for y in (34, 366))
    rows = "".join(
        at(SYMBOLS[key], 530, 74 + i * 42, 30) + text("3×", 554, 81 + i * 42, 15, "#c4b5fd", "start")
        + text(f"×{symbol.pays // 100}", 690, 82 + i * 42, 20, WHITE if i else GOLD, "end")
        for i, (key, symbol) in enumerate(slots.SYMBOLS.items()))
    return (f'<defs>{gradient("m", "#f43f8e", "#6d28d9", 70)}{gradient("n", "#1e1b4b", "#0f1022", 90)}</defs>'
            f'<rect width="{W}" height="{H}" fill="url(#n)"/><rect x="18" y="16" width="470" height="368" rx="30" fill="url(#m)"/>'
            f'<rect x="{left - 14}" y="42" width="{3 * wide + 24 + 28}" height="{3 * high + 28}" rx="16" fill="#1e1b4b"/>{bulbs}'
            + "".join(f'<rect x="{x}" y="{y}" width="{wide}" height="{3 * high}" fill="#fffdf5"/>' for x, y in layout.REELS)
            + f'<rect x="502" y="16" width="202" height="368" rx="22" fill="{PANEL}"/>{text("FIVE LINES", 603, 44, 13, "#a5b4fc")}{rows}'
            + text("Star = any symbol", 603, 365, 13, "#a5b4fc"))


def cell(name: str, blurred: bool = False) -> str:
    wide, high = layout.CELL
    shape = at(SYMBOLS[name], wide / 2, high / 2, 74)
    defs = '<filter id="f" x="-20%" y="-50%" width="140%" height="200%"><feGaussianBlur stdDeviation="0 9"/></filter>'
    return (f'<defs>{defs}</defs><rect width="{wide}" height="{high}" fill="#fffdf5"/>'
            + (f'<g filter="url(#f)">{shape}</g>' if blurred else shape + f'<path d="M10 {high - .5}H{wide - 10}" stroke="#e9dfc2"/>'))


def betting() -> str:
    (wide, high), (left, top) = layout.FIELD, layout.FIELD_AT
    line, green = 'stroke="#f8e7b9" stroke-width="2"', "#0b6b4b"

    def field(x, y, w, h, label, fill, size=20):
        return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" {line}/>'
                + text(label, x + w / 2, y + h / 2 + size * .36, size))

    parts = [f'<rect width="{W}" height="{H}" fill="#3d210b"/><rect x="9" y="9" width="{W - 18}" height="{H - 18}" rx="24" '
             f'fill="{green}" stroke="#d9a441" stroke-width="2"/>',
             f'<path d="M{left} {top}H{left - 30}Q{left - 52} {top} {left - 52} {top + 22}V{top + 3 * high - 22}'
             f'Q{left - 52} {top + 3 * high} {left - 30} {top + 3 * high}H{left}Z" fill="#16a34a" {line}/>',
             text("0", left - 26, top + high * 1.5 + 9, 24)]
    for number in range(1, 37):
        x, y = layout.spot(f"n{number}")
        parts.append(field(x - wide / 2, y - high / 2, wide, high, number,
                           "#dc2645" if roulette.color(number) == "red" else "#1d1e33", 21))
    for column in (1, 2, 3):
        x, y = layout.spot(f"column{column}")
        parts.append(field(x - wide / 2, y - high / 2, wide, high, "2:1", green, 16))
    for index, label in enumerate(("1 to 12", "13 to 24", "25 to 36")):
        parts.append(field(left + index * 4 * wide, top + 3 * high, 4 * wide, 52, label, green, 17))
    for index, (label, fill) in enumerate((("1 to 18", green), ("Even", green), ("Red", "#dc2645"), ("Black", "#1d1e33"),
                                           ("Odd", green), ("19 to 36", green))):
        parts.append(field(left + index * 2 * wide, top + 3 * high + 52, 2 * wide, 52, label, fill, 16))
    return "".join(parts) + text("EUROPEAN ROULETTE", left, 41, 15, GOLD, "start", extra='letter-spacing="3"')


def wheel_scene() -> str:
    (x, y), size = layout.WHEEL_AT, layout.WHEEL_SIZE
    return (f'<defs>{gradient("g", "#4c0519", "#0f1022", 20)}{glow("l", CORAL, .35)}</defs><rect width="{W}" height="{H}" '
            f'fill="url(#g)"/><circle cx="{x}" cy="{y}" r="250" fill="url(#l)"/>{at(wheel_shape(100), x, y, size)}'
            '<rect x="404" y="20" width="296" height="360" rx="24" fill="#000" opacity=".32"/>')


def space() -> str:
    (left, bottom), high = layout.CURVE_AT, layout.CURVE[1]
    grid = "".join(f'<path d="M{left} {bottom - high * i / 4}H{W - 24}" stroke="#a5b4fc" stroke-opacity=".13" stroke-width="1.5"/>'
                   for i in range(5))
    return (f'<defs>{gradient("g", "#1e1b4b", "#0b0c1d", 60)}{glow("p", "#a78bfa", .35)}</defs><rect width="{W}" height="{H}" '
            f'fill="url(#g)"/><circle cx="610" cy="330" r="230" fill="url(#p)"/>{sky(3, W, H, 90)}'
            '<circle cx="640" cy="348" r="90" fill="#4c1d95"/><circle cx="640" cy="348" r="90" fill="#7c3aed" opacity=".5"/>'
            '<ellipse cx="612" cy="318" rx="26" ry="12" fill="#a78bfa" opacity=".4"/><ellipse cx="662" cy="366" rx="34" ry="14" '
            'fill="#4c1d95" opacity=".6"/><ellipse cx="640" cy="348" rx="136" ry="22" fill="none" stroke="#c4b5fd" stroke-opacity=".5" '
            f'stroke-width="7" transform="rotate(-16 640 348)"/>{grid}<path d="M{left} 40V{bottom}H{W - 24}" fill="none" '
            'stroke="#a5b4fc" stroke-opacity=".5" stroke-width="3" stroke-linecap="round"/>')


def minefield() -> str:
    step, (x, y) = layout.TILE_STEP, layout.TILES_AT
    return (f'<defs>{gradient("g", "#334155", "#0f172a", 60)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/>{sky(21, W, H, 30)}'
            f'<rect x="{x - 12}" y="{y - 11}" width="{5 * step + 18}" height="{5 * step + 16}" rx="20" fill="#000" opacity=".3"/>'
            f'<rect x="20" y="20" width="290" height="360" rx="24" fill="#000" opacity=".26"/>{at(BOMB, 66, 66, 56)}'
            + text("Mines", 104, 78, 32, anchor="start"))


def tile(kind: str) -> str:
    size = layout.TILE
    fill, edge = {"closed": ("#64748b", "#475569"), "gem": ("#134e4a", "#0f3d3a"), "ghost": ("#1e293b", "#172033"),
                  "bomb": ("#1e293b", "#172033"), "boom": ("#e11d48", "#9f1239")}[kind]
    inside = {"closed": f'<rect x="7" y="6" width="{size - 14}" height="10" rx="5" fill="#fff" opacity=".18"/>'
                        + star(size / 2, size / 2 + 1, 10, 4, 4, fill="#fff", opacity=".35"),
              "gem": at(GEM, size / 2, size / 2 - 1, 44), "ghost": at(GEM, size / 2, size / 2 - 1, 34, extra='opacity=".35"'),
              "bomb": at(BOMB, size / 2, size / 2 - 1, 44, extra='opacity=".75"'),
              "boom": star(size / 2, size / 2, 33, 20, 10, fill=AMBER) + at(BOMB, size / 2, size / 2 - 1, 46)}[kind]
    return (f'<rect width="{size}" height="{size}" rx="13" fill="{edge}"/><rect width="{size}" height="{size - 5}" rx="13" '
            f'fill="{fill}"/>{inside}')


def pegs(risk: str) -> str:
    def heat(pays: int) -> tuple[str, str]:
        for least, colours in ((1000, ("#e11d48", "#9f1239")), (300, ("#f43f5e", "#be123c")), (150, ("#f97316", "#c2410c")),
                               (100, ("#f59e0b", "#b45309")), (0, ("#64748b", "#475569"))):
            if pays >= least:
                return colours
        return "", ""

    parts = [f'<defs>{gradient("g", "#155e75", "#0b1226", 60)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/>'
             f'{sky(33, W, H, 24)}<rect x="488" y="20" width="212" height="360" rx="24" fill="#000" opacity=".3"/>']
    for row in range(plinko.ROWS):
        for place in range(row + 3):
            x, y = layout.peg(row, place)
            parts.append(f'<circle cx="{x}" cy="{y}" r="4.5" fill="#ecfeff"/>')
    for index, pays in enumerate(plinko.slots(risk)):
        (one, two), x, y = heat(pays), layout.plinko_slot(index), layout.SLOTS_TOP
        label = f"{pays / 100:g}"
        parts.append(f'<rect x="{x - 15.5}" y="{y}" width="31" height="34" rx="7" fill="{two}"/><rect x="{x - 15.5}" y="{y}" '
                     f'width="31" height="30" rx="7" fill="{one}"/>' + text(label, x, y + 20, 13 if len(label) < 3 else 11.5))
    return "".join(parts)


def grid() -> str:
    step, (left, bottom) = layout.HOLE_STEP, layout.HOLES_AT
    top, wide = bottom - 5 * step, 6 * step
    return (f'<defs>{gradient("g", "#1e3a8a", "#0b1030", 60)}{gradient("b", "#60a5fa", "#2563eb", 90)}</defs><rect width="{W}" '
            f'height="{H}" fill="url(#g)"/>{sky(44, W, H, 40)}<rect x="{left - 42}" y="{top - 40}" width="{wide + 84}" '
            f'height="{5 * step + 80}" rx="26" fill="#1d4ed8"/><rect x="{left - 42}" y="{top - 40}" width="{wide + 84}" '
            f'height="{5 * step + 74}" rx="26" fill="url(#b)"/>' + "".join(
                f'<circle cx="{left + column * step}" cy="{bottom - row * step}" r="{layout.HOLE / 2 + 2}" fill="#1e3a8a"/>'
                for column in range(connect4.COLUMNS) for row in range(connect4.ROWS)))


def stage() -> str:
    return (f'<defs>{gradient("l", "#4338ca", "#1e1b4b", 20)}{gradient("r", "#be123c", "#4c0519", 160)}</defs>'
            f'<rect width="{W}" height="{H}" fill="url(#l)"/><path d="M400 0H{W}V{H}H320Z" fill="url(#r)"/>'
            f'<path d="M400 0 320 {H}" stroke="#fff" stroke-width="6"/>{sky(55, W, H, 40)}'
            '<circle cx="360" cy="200" r="42" fill="#fff"/>' + text("VS", 360, 214, 38, INK))


CATEGORIES = {
    "general": ("#818cf8", "#3730a3", at(SYMBOLS["star"], 50, 50, 84)),
    "science": ("#34d399", "#065f46", '<path d="M38 8h24v6h-4v24l24 40c5 9-1 16-9 16H27c-8 0-14-7-9-16l24-40V14h-4Z" fill="#ecfdf5"/>'
                '<path d="M33 60h34l13 22c3 5-1 8-6 8H26c-5 0-9-3-6-8Z" fill="#a78bfa"/><circle cx="44" cy="74" r="4" fill="#fff"/>'
                '<circle cx="57" cy="81" r="3" fill="#fff"/><circle cx="54" cy="67" r="2.5" fill="#fff"/>'),
    "nature": ("#a3e635", "#3f6212", SYMBOLS["clover"]),
    "geography": ("#38bdf8", "#075985", '<circle cx="50" cy="50" r="44" fill="#e0f2fe"/><path d="M30 14c14-6 24 0 22 10s-16 8-18 18-16 6-22 '
                  '2c0-12 6-24 18-30ZM58 48c12-6 28-4 34 4-2 16-12 30-26 36-8-4-4-12-8-20s-6-16 0-20ZM26 62c8-2 14 4 12 12-2 6-6 8-8 '
                  '8-8-6-12-12-14-18Z" fill="#22c55e"/>'),
    "history": ("#fbbf24", "#92400e", '<path d="M50 8 94 32H6Z" fill="#fff7ed"/><rect x="10" y="36" width="80" height="8" fill="#fed7aa"/>'
                + "".join(f'<rect x="{x}" y="47" width="11" height="33" fill="#fff7ed"/>' for x in (16, 35, 54, 73))
                + '<rect x="6" y="83" width="88" height="10" rx="2" fill="#fed7aa"/>'),
    "screen": ("#f472b6", "#831843", '<rect x="8" y="36" width="84" height="54" rx="8" fill="#fdf2f8"/><path d="m8 30 82-16 3 13-82 16Z" '
               f'fill="{INK}"/><path d="m22 27 12-2 6 12-12 2ZM46 23l12-2 6 12-12 2ZM70 18l12-2 6 11-12 3Z" fill="#fff"/>'
               '<path d="M42 50v28l25-14Z" fill="#ec4899"/>'),
    "games": ("#22d3ee", "#155e75", emblem("lobby")),
    "sports": ("#fb923c", "#9a3412", '<path d="M26 10h48v22c0 18-8 30-24 32-16-2-24-14-24-32Z" fill="#fde047"/><path d="M26 16H10c0 18 6 28 20 '
               '30M74 16h16c0 18-6 28-20 30" stroke="#fde047" stroke-width="7" fill="none"/><path d="M45 62h10v14H45Z" fill="#facc15"/>'
               '<rect x="28" y="76" width="44" height="14" rx="4" fill="#fff"/>' + star(50, 34, 13, 5.5, fill="#fff")),
    "food": ("#f87171", "#7f1d1d", SYMBOLS["cherry"]),
    "own": ("#a78bfa", "#5b21b6", '<path d="M14 84 20 62 68 14c4-4 10-4 14 0l4 4c4 4 4 10 0 14L38 80Z" fill="#fde047"/><path d="m60 22 18 18 '
            '8-8c4-4 4-10 0-14l-4-4c-4-4-10-4-14 0Z" fill="#fb7185"/><path d="M14 84 20 62 38 80Z" fill="#fff"/>'),
}


def question(category: str) -> str:
    one, two, shape = CATEGORIES[category]
    return (f'<defs>{gradient("g", one, two, 15)}{glow("l", WHITE, .3)}</defs><rect width="720" height="150" fill="url(#g)"/>'
            f'<circle cx="360" cy="75" r="200" fill="url(#l)"/>{sky(len(category) * 31, 720, 150, 26)}'
            + "".join(at(shape, x, y, size, turn, f'opacity="{opacity}"') for x, y, size, turn, opacity in (
                (96, 84, 74, -14, .35), (214, 50, 54, 10, .25), (360, 75, 106, 0, 1), (506, 98, 54, -8, .25),
                (624, 62, 74, 14, .35))))


# ------------------------------------------------------------------------------------------ files

class Painter:
    def __init__(self, browser):
        self.page = browser.new_page(viewport={"width": W, "height": H})
        faces = ""
        for family, name in (("Poppins", "Poppins-Bold.ttf"), ("Noto", "NotoSans-Bold.ttf")):
            data = base64.b64encode((ASSETS / "fonts" / name).read_bytes()).decode()
            faces += f"@font-face {{ font-family: {family}; font-weight: 700; src: url(data:font/ttf;base64,{data}); }}"
        self.page.set_content(f"<style>{faces} body {{ margin: 0; background: transparent; }} svg {{ display: block; }}"
                              '</style><p style="font: 700 1px Poppins">.</p><div id="here"></div>')
        self.page.evaluate("document.fonts.ready")
        self.page.add_style_tag(content="p { position: absolute; opacity: 0; }")

    def draw(self, shape: str, wide: float, high: float, box: str | None = None) -> Image.Image:
        markup = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{wide}" height="{high}" '
                  f'viewBox="{box or f"0 0 {wide} {high}"}">{shape}</svg>')
        self.page.evaluate("markup => { document.getElementById('here').innerHTML = markup; }", markup)
        shot = self.page.screenshot(clip={"x": 0, "y": 0, "width": wide, "height": high}, omit_background=True)
        return Image.open(io.BytesIO(shot)).convert("RGBA")


def save(image: Image.Image, name: str, colours: int = 255):
    """With a palette, which the plugin reads much faster than full colour."""
    path = ASSETS / f"{name}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    if image.mode != "P":
        if image.getextrema()[3][0] == 255:
            image = image.convert("RGB").quantize(colours, Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG)
        else:
            image = image.quantize(colours, Image.Quantize.FASTOCTREE)
    image.save(path, optimize=True)


def save_together(images: dict[str, Image.Image], colours: int = 255):
    """All with the same palette, so that they fit into one animation."""
    wide, high = max(image.width for image in images.values()), sum(image.height for image in images.values())
    sheet, top = Image.new("RGB", (wide, high)), 0
    for image in images.values():
        sheet.paste(image.convert("RGB"), (0, top))
        top += image.height
    palette = sheet.quantize(colours, Image.Quantize.MEDIANCUT)
    for name, image in images.items():
        flat = image.convert("RGB").quantize(palette=palette, dither=Image.Dither.NONE)
        path = ASSETS / f"{name}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        # Not optimize, which would sort the palette differently in each file.
        flat.save(path, optimize=False, compress_level=9, bits=8)


def logos(paint: Painter):
    for game in (*NAMES, "lobby"):
        save(paint.draw(logo(game), 128, 128, "0 0 100 100"), f"logos/{game}", 200)


def covers(paint: Painter):
    for game in (*NAMES, "lobby"):
        save(paint.draw(cover(game), *layout.COVER), f"covers/{game}")
    for category in CATEGORIES:
        save(paint.draw(question(category), 720, 150), f"questions/{category}", 128)


def playing_cards(paint: Painter):
    save(paint.draw(felt(), W, H), "blackjack/table")
    save(paint.draw(high_table(), W, H), "higherlower/table")
    for folder, (wide, high) in (("cards", layout.CARD), ("bigcards", layout.BIG_CARD)):
        for card in cards.DECK:
            save(paint.draw(card_shape(card, wide, high), wide, high), f"{folder}/{card}", 48)
        save(paint.draw(back_shape(wide, high), wide, high), f"{folder}/back", 48)


def slot_machine(paint: Painter):
    images = {"slots/machine": paint.draw(machine(), W, H)}
    for name in slots.SYMBOLS:
        images[f"slots/{name}"] = paint.draw(cell(name), *layout.CELL)
        images[f"slots/{name}-fast"] = paint.draw(cell(name, True), *layout.CELL)
    save_together(images)


def roulette_table(paint: Painter):
    save(paint.draw(betting(), W, H), "roulette/table")
    save_together({"roulette/wheel": paint.draw(wheel_scene(), W, H)}, 250)
    save(paint.draw(chip(18, 18, 36, VIOLET), 36, 36), "roulette/chip", 64)


def crash(paint: Painter):
    save(paint.draw(space(), W, H), "crash/space")
    for turn in range(20, 81, 10):
        save(paint.draw(at(ROCKET, 48, 48, 84, turn), 96, 96), f"crash/rocket{turn}", 64)
    boom = star(70, 70, 68, 40, 11, fill="#f97316") + star(70, 70, 48, 28, 9, fill=GOLD) + star(70, 70, 26, 16, 8, fill=WHITE)
    save(paint.draw(boom, 140, 140), "crash/boom", 64)
    saved = ('<path d="M12 44C12 18 30 6 50 6s38 12 38 38c-6-6-13-6-19 0-6-6-13-6-19 0-6-6-13-6-19 0-6-6-13-6-19 0Z" fill="#fb7185"/>'
             '<path d="M31 44C31 20 40 8 50 6c10 2 19 14 19 38-6-6-13-6-19 0-6-6-13-6-19 0Z" fill="#fff"/><path d="M12 44 44 76M88 44 56 '
             '76M31 44l14 30M69 44 55 74" stroke="#cbd5e1" stroke-width="2"/><circle cx="50" cy="80" r="11" fill="#f8fafc"/>'
             '<path d="M42 78a8 7 0 0 1 16 0v3H42Z" fill="#1e3a8a"/><rect x="42" y="90" width="16" height="10" rx="4" fill="#f8fafc"/>')
    save(paint.draw(at(saved, 55, 55, 108), 110, 110), "crash/saved", 64)


def mines(paint: Painter):
    save(paint.draw(minefield(), W, H), "mines/field")
    for kind in ("closed", "gem", "ghost", "bomb", "boom"):
        save(paint.draw(tile(kind), layout.TILE, layout.TILE), f"mines/{kind}", 64)


def plinko_boards(paint: Painter):
    save_together({f"plinko/{risk}": paint.draw(pegs(risk), W, H) for risk in plinko.TABLES}, 245)
    ball = ('<circle cx="11" cy="11" r="10" fill="#b45309"/><circle cx="11" cy="10.3" r="8.6" fill="#fbbf24"/>'
            '<circle cx="8" cy="7.5" r="2.6" fill="#fff7d6"/>')
    save(paint.draw(ball, 22, 22), "plinko/ball", 16)


def connect(paint: Painter):
    save(paint.draw(grid(), W, H), "connect4/board")
    size = layout.HOLE
    for index, colours in enumerate((RED_DISC, GOLD_DISC)):
        shape = disc(size / 2, size / 2, size, *colours)
        save(paint.draw(shape, size, size), f"connect4/disc{index}", 48)
    ring = f'<circle cx="{size / 2}" cy="{size / 2}" r="{size / 2 - 3}" fill="none" stroke="#fff" stroke-width="5"/>'
    save(paint.draw(ring, size, size), "connect4/ring", 32)


def hands(paint: Painter):
    save(paint.draw(stage(), W, H), "rps/stage")
    size = layout.HAND
    for kind in ("rock", "paper", "scissors"):
        shape = at(hand_shape(kind), size / 2, size / 2, size - 8)
        save(paint.draw(shape, size, size), f"rps/{kind}0", 64)
        save(paint.draw(f'<g transform="translate({size} 0) scale(-1 1)">{shape}</g>', size, size), f"rps/{kind}1", 64)
    hidden = (f'<circle cx="{size / 2}" cy="{size / 2}" r="70" fill="#000" opacity=".3"/>' + text("?", size / 2, size / 2 + 36, 100))
    save(paint.draw(hidden, size, size), "rps/hidden", 32)


def page_logos(_):
    """The same logos inside the dashboard page, as shapes."""
    markup = "\n".join(
        f'<symbol id="logo-{game}" viewBox="0 0 100 100">{logo(game)}</symbol>' for game in (*NAMES, "lobby"))
    content = PAGE.read_text(encoding="utf-8")
    content = re.sub(r"(<!-- logos -->\n).*?(<!-- /logos -->)", lambda found: f"{found[1]}{markup}\n{found[2]}", content,
                     flags=re.DOTALL)
    PAGE.write_text(content, encoding="utf-8")


PARTS = {
    "logos": logos, "covers": covers, "cards": playing_cards, "slots": slot_machine, "roulette": roulette_table,
    "crash": crash, "mines": mines, "plinko": plinko_boards, "connect4": connect, "rps": hands, "page": page_logos,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Draw the pictures of the Games plugin.")
    parser.add_argument("parts", nargs="*", metavar="part", help=f"any of: {', '.join(PARTS)}")
    parser.add_argument("--chromium", help="a Chromium to use instead of Playwright's own")
    args = parser.parse_args()
    if unknown := set(args.parts) - set(PARTS):
        print(f"error: there is no part called {', '.join(sorted(unknown))}", file=sys.stderr)
        return 1
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chromium)
        painter = Painter(browser)
        for part in args.parts or PARTS:
            PARTS[part](painter)
            print(part)
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
