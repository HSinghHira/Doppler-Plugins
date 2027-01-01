#!/usr/bin/env python3
# ruff: noqa: E501 (a shape is easier to read in one line)
"""Draw the pictures of the Games plugin, games/assets, from the shapes in this file.

Only needed to change how the games look. Every shape here was made for this plugin,
except the flags of countries, which come from flag-icons.

    pip install playwright pillow && playwright install chromium
    python scripts/draw_games.py                 # everything, and the logos in games/page.html
    python scripts/draw_games.py logos covers    # only some parts
    python scripts/draw_games.py --chromium /path/to/chromium
    python scripts/draw_games.py flags --flags /path/to/flag-icons
"""

import argparse
import base64
import io
import math
import random
import re
import sys
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from games import layout  # noqa: E402
from games.rules import cards, colourclash, connect4, plinko, roulette, scratch, slots  # noqa: E402
from games.rules import flags as countries  # noqa: E402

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
    "trivia": ("#a78bfa", "#5b21b6"), "baccarat": ("#f59e0b", "#7c2d12"), "videopoker": ("#3b82f6", "#1e1b4b"),
    "tower": ("#fb923c", "#9a3412"), "keno": ("#8b5cf6", "#3b0764"), "scratch": ("#facc15", "#a16207"),
    "lottery": ("#ec4899", "#701a75"), "poker": ("#059669", "#022c22"), "tictactoe": ("#14b8a6", "#134e4a"),
    "hangman": ("#38bdf8", "#1e3a8a"), "counting": ("#d946ef", "#581c87"), "lobby": ("#818cf8", "#3730a3"),
    "horserace": ("#84cc16", "#3f6212"), "colourclash": ("#fb923c", "#9f1239"), "battleship": ("#0ea5e9", "#0c4a6e"),
    "wordguess": ("#22c55e", "#14532d"), "flags": ("#38bdf8", "#4338ca"),
}
NAMES = {
    "blackjack": "Blackjack", "slots": "Slots", "roulette": "Roulette", "crash": "Crash", "mines": "Mines",
    "plinko": "Plinko", "higherlower": "Higher or Lower", "baccarat": "Baccarat", "videopoker": "Video Poker",
    "tower": "Tower", "keno": "Keno", "scratch": "Scratch Cards", "lottery": "Lottery", "poker": "Poker",
    "rps": "Rock Paper Scissors", "connect4": "Connect 4", "tictactoe": "Tic-Tac-Toe", "hangman": "Hangman",
    "counting": "Counting", "trivia": "Trivia", "horserace": "Horse Race", "colourclash": "Colour Clash",
    "battleship": "Battleship", "wordguess": "Word Guess", "flags": "Guess the Flag",
}
LINES = {
    "blackjack": "Get closer to 21 than the dealer", "slots": "Three reels, five lines",
    "roulette": "Place your chips, spin the wheel", "crash": "Get out before the rocket explodes",
    "mines": "Find the gems, avoid the bombs", "plinko": "Drop the ball, hope for the edge",
    "higherlower": "Guess the next card", "rps": "Best hands win", "connect4": "Four in a row wins",
    "trivia": "Who knows the answer first?", "baccarat": "Player, banker or a tie", "videopoker": "Hold, draw and win from jacks",
    "tower": "How high do you dare to climb?", "keno": "Ten of 40 numbers are drawn", "scratch": "Three of the same win",
    "lottery": "Up to three members win", "poker": "Texas Hold'em for two to six", "tictactoe": "Three in a row wins",
    "hangman": "Guess the word, save the balloons", "counting": "Count up, one number each",
    "horserace": "Six horses, one winner", "colourclash": "Get rid of your cards first", "battleship": "Find all hidden ships",
    "wordguess": "Five letters, six tries", "flags": "Which country is it?", "lobby": "Pick a game and have fun",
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


BALLOONS = ("#fb7185", "#fbbf24", "#34d399", "#38bdf8", "#a78bfa", "#f472b6", "#fb923c")


def balloon(colour: str) -> str:
    return (f'<path d="M50 4c24 0 38 18 38 38 0 22-18 40-34 46h-8C30 82 12 64 12 42 12 22 26 4 50 4Z" fill="{colour}"/>'
            f'<path d="M50 4c24 0 38 18 38 38 0 22-18 40-34 46 14-14 18-40 12-60-3-11-9-19-16-24Z" fill="#000" opacity=".13"/>'
            f'<path d="m50 84 9 13H41Z" fill="{colour}"/><ellipse cx="33" cy="30" rx="7" ry="12" fill="#fff" opacity=".55" transform="rotate(25 33 30)"/>')


CROWN = ('<path d="M8 84 2 30l25 19L50 12l23 37 25-19-6 54Z" fill="#fbbf24"/><path d="M50 12l23 37 25-19-6 54H50Z" fill="#f59e0b"/>'
         '<rect x="8" y="76" width="84" height="12" rx="4" fill="#fde68a"/><circle cx="50" cy="60" r="7" fill="#f43f5e"/>')


def steps(x: float, bottom: float, wide: float, tops: tuple[float, float, float], gap: float = 4, radius: float = 5) -> str:
    """A podium: second, first and third place."""
    return "".join(f'<rect x="{x + side * (wide + gap / 2) - wide / 2:.1f}" y="{bottom - high}" width="{wide}" height="{high}" rx="{radius}" fill="{fill}"/>'
                   for side, high, fill in zip((-1, 0, 1), tops, ("#e2e8f0", "#fde047", "#fdba74"), strict=True))


def face(mood: str) -> str:
    """Somebody small who hangs on to balloons."""
    eyes = {"happy": '<circle cx="42" cy="29" r="3.2" fill="#1b1c36"/><circle cx="58" cy="29" r="3.2" fill="#1b1c36"/>',
            "sad": '<path d="m38 26 7 6m0-6-7 6M55 26l7 6m0-6-7 6" stroke="#1b1c36" stroke-width="2.6" stroke-linecap="round"/>'}[mood]
    mouth = {"happy": "M42 37q8 8 16 0", "sad": "M43 41q7-7 14 0"}[mood]
    return ('<path d="M34 54 14 20M66 54 86 20" stroke="#8a4b2a" stroke-width="11" stroke-linecap="round"/>'
            '<path d="M34 54 14 20M66 54 86 20" stroke="#ffcf9f" stroke-width="7" stroke-linecap="round"/>'
            '<path d="M41 82v14M59 82v14" stroke="#1e3a8a" stroke-width="10" stroke-linecap="round"/>'
            '<path d="M32 50h36l4 34H28Z" fill="#f43f5e"/><path d="M30 66h40l1 8H29Z" fill="#fff" opacity=".85"/>'
            f'<circle cx="50" cy="30" r="21" fill="#ffcf9f" stroke="#8a4b2a" stroke-width="2"/><path d="M29 27C30 8 70 8 71 27 62 18 46 16 29 27Z" '
            f'fill="#7c2d12"/>{eyes}<path d="{mouth}" stroke="#1b1c36" stroke-width="2.6" fill="none" stroke-linecap="round"/>')


def cross(colour: str = "#38bdf8", dark: str = "#0369a1") -> str:
    return (f'<path d="m22 25 56 56M78 25 22 81" stroke="{dark}" stroke-width="18" stroke-linecap="round"/>'
            f'<path d="m22 21 56 56M78 21 22 77" stroke="{colour}" stroke-width="18" stroke-linecap="round"/>')


def ring(colour: str = "#fb7185", dark: str = "#be123c") -> str:
    return (f'<circle cx="50" cy="53" r="31" fill="none" stroke="{dark}" stroke-width="17"/>'
            f'<circle cx="50" cy="49" r="31" fill="none" stroke="{colour}" stroke-width="17"/>')


def ticket(number: str = "777", colour: str = "#fde047", dark: str = "#a16207") -> str:
    return (f'<path d="M4 26h92v16a9 9 0 0 0 0 18v16H4V60a9 9 0 0 0 0-18Z" fill="{colour}"/>'
            f'<path d="M30 28v46" stroke="{dark}" stroke-width="2.5" stroke-dasharray="4 4"/>'
            + star(17, 51, 9, 4, fill=dark) + text(number, 62, 59, 23, dark))


def lotto(x: float, y: float, size: float, number: int, colour: str) -> str:
    return (f'<circle cx="{x}" cy="{y}" r="{size / 2}" fill="{colour}"/><circle cx="{x}" cy="{y}" r="{size * .29}" fill="#fff"/>'
            f'<circle cx="{x - size * .2}" cy="{y - size * .3}" r="{size * .07}" fill="#fff" opacity=".7"/>'
            + text(str(number), x, y + size * .115, size * .31, INK))


def turret() -> str:
    """A tower in a box of 100."""
    windows = "".join(f'<path d="M{x} {y + 9}v-5a4 4 0 0 1 8 0v5Z" fill="#fde047"/>' for x, y in ((37, 40), (55, 40), (37, 58), (55, 58)))
    return ('<path d="M24 20h10v7h8v-7h16v7h8v-7h10v16H24Z" fill="#fed7aa"/><path d="M29 36h42v54H29Z" fill="#ffedd5"/><path d="M56 36h15v54H56Z" '
            f'fill="#fdba74" opacity=".55"/>{windows}<path d="M43 90V80a7 7 0 0 1 14 0v10Z" fill="#9a3412"/><path d="M50 20V6l14 5-14 5" fill="#ef4444" '
            'stroke="#7f1d1d" stroke-width="1.6"/><rect x="18" y="89" width="64" height="5" rx="2.5" fill="#9a3412"/>')


def small_card(card: int) -> str:
    """A card for the poker table, simple enough to be read when it is tiny."""
    wide, high = layout.SMALL_CARD
    index, colour = card // 13, INK if card // 13 % 2 == 0 else RED
    return (f'<rect x="1" y="1" width="{wide - 2}" height="{high - 2}" rx="6" fill="#fdfcf7" stroke="#c9c7d8"/>'
            + text(cards.RANKS[card % 13], wide / 2, 26, 25, colour, extra='letter-spacing="-1.5"') + suit(index, wide / 2, 42, 22))


# Horse Race: a coat, a mane and the colours of the rider for each horse.
COATS = (("#8a5230", "#3b1f10", "#ef4444"), ("#d9a066", "#fff4dc", "#3b82f6"), ("#4b4453", "#191521", "#facc15"),
         ("#e7e2dc", "#9a948d", "#a855f7"), ("#a8442a", "#4a160c", "#f8fafc"), ("#6b4a38", "#e8d3bd", "#fb923c"))
# Hooves in four moments of a gallop, each leg as knee and hoof, from the back to the front.
GALLOP = (((-14, 15, -24, 22), (-8, 17, -17, 26), (12, 15, 23, 18), (8, 17, 18, 25)),
          ((-9, 16, -14, 27), (-5, 17, -6, 28), (10, 17, 15, 27), (7, 17, 8, 28)),
          ((-3, 16, 3, 24), (-6, 17, 0, 27), (4, 17, -3, 24), (8, 16, 2, 27)),
          ((-8, 16, -4, 27), (-12, 15, -13, 27), (9, 15, 15, 21), (6, 17, 6, 27)))


def horse(index: int, leg: int = 0, rider: bool = True) -> str:
    """A galloping horse in a box of 96 by 52, its nose at the right edge."""
    coat, mane, silk = COATS[index]
    lift = (0, 1, 2, 1)[leg]
    legs = "".join(f'<path d="M{44 + x * .9:.1f} 30 {44 + x:.1f} {16 + y:.1f} {44 + hx:.1f} {20 + hy:.1f}" stroke="{coat}" stroke-width="4.4" fill="none" '
                   f'stroke-linecap="round" stroke-linejoin="round" opacity="{1 if at % 2 == 0 else .75}"/><circle cx="{44 + hx:.1f}" cy="{20 + hy:.1f}" r="2.3" fill="{mane}"/>'
                   for at, (x, y, hx, hy) in enumerate(GALLOP[leg]))
    body = (f'<path d="M24 24C14 20 8 24 4 32c8-3 12-1 20 0Z" fill="{mane}"/><path d="M22 25c2-7 12-8 22-7 9 1 14-1 20-8l7-7 3 3 6 3 15 9-1 5-5 1-12-3c-3 9-9 14-16 15-10 2-22 3-30 1-7-2-10-6-9-12Z" fill="{coat}"/>'
            f'<path d="M73 3 62 7C55 13 53 18 46 19l7 2c8-3 12-9 20-14Z" fill="{mane}"/><path d="m70 5 1-5 5 5Z" fill="{coat}"/><circle cx="80" cy="10" r="1.5" fill="#0f1022"/>')
    man = (f'<path d="M40 19 46 7l9 3-4 10Z" fill="{silk}"/><path d="m50 9 11 5" stroke="{silk}" stroke-width="3.6" stroke-linecap="round"/><path d="m43 19 8 2-1 7" stroke="#fff" stroke-width="3.6" '
           f'stroke-linecap="round" fill="none"/><circle cx="54" cy="5" r="4" fill="#ffcf9f"/><path d="M49.5 4.5a4.6 4.6 0 0 1 9 0h2v1.200H49.5Z" fill="{silk}"/>' if rider else "")
    return f'<g transform="translate(0 {lift})">{legs}{body}{man}</g>'


CLASH = {"red": ("#ef4444", "#991b1b"), "yellow": ("#fbbf24", "#b45309"), "green": ("#22c55e", "#15803d"), "blue": ("#3b82f6", "#1e40af")}
SIGNS = {
    "red": '<path d="M52 4c4 18 28 28 28 56 0 20-14 34-30 34S20 82 20 62c0-14 8-22 14-34 4 8 6 12 10 14 6-10 4-24 8-38Z"/>',
    "yellow": '<circle cx="50" cy="50" r="24"/>' + "".join(f'<rect x="45" y="4" width="10" height="16" rx="5" transform="rotate({turn} 50 50)"/>' for turn in range(0, 360, 45)),
    "green": '<path d="M12 88C10 40 36 10 90 10c2 52-24 80-64 72l-8 12Z"/>',
    "blue": '<path d="M4 44c14-22 30-22 46-6s32 14 46-4v18c-14 20-32 20-46 4S18 42 4 62ZM4 72c14-20 30-20 46-4s32 14 46-4v14c-14 18-32 20-46 4s-32-14-46 4Z"/>',
}
TURNING = '<path d="M20 44a31 31 0 0 1 54-15l8-8 4 29-29-3 8-8a19 19 0 0 0-32 9ZM80 56a31 31 0 0 1-54 15l-8 8-4-29 29 3-8 8a19 19 0 0 0 32-9Z"/>'
BLOCKED = '<path d="M50 8a42 42 0 1 0 0 84 42 42 0 0 0 0-84Zm0 14c6 0 12 2 16 5L27 66a28 28 0 0 1 23-44Zm0 56c-6 0-12-2-16-5l39-39a28 28 0 0 1-23 44Z" fill-rule="evenodd"/>'


def four(x: float, y: float, size: float) -> str:
    """A joker's diamond in all colours."""
    return at("".join(f'<path d="M50 50 {a} {b}Z" fill="{CLASH[name][0]}"/>' for name, a, b in (
        ("red", "50 4", "4 50"), ("yellow", "50 4", "96 50"), ("green", "50 96", "4 50"), ("blue", "50 96", "96 50"))), x, y, size)


def clash_card(colour: str, face: str) -> str:
    """A card for Colour Clash in a box of 88 by 128. Each colour also has a sign of its own."""
    one, two = CLASH.get(colour, ("#312e81", "#1b1c36"))
    label = {"block": "", "turn": "", "joker": ""}.get(face, face)
    corner = text(label, 15, 26, 21 if len(label) < 2 else 17) if label else at(
        {"block": BLOCKED, "turn": TURNING}.get(face, ""), 16, 19, 18, extra='fill="#fff"') if face != "joker" else four(16, 19, 19)
    shape = at(SIGNS[colour], 44, 64, 104, extra='fill="#fff" opacity=".16"') if colour else ""
    if face in ("joker", "+3"):
        middle = four(44, 64, 62) + (f'<circle cx="44" cy="64" r="20" fill="{INK}"/>' + text("+3", 43, 72, 22) if face == "+3" else star(44, 65, 15, 6.5, fill=WHITE))
        if colour:
            middle += f'<rect x="5" y="5" width="78" height="118" rx="9" fill="none" stroke="{one}" stroke-width="5"/>'
            one, two = CLASH[colour][1], "#1b1c36"
    elif label:
        middle = text(label, 44, 64 + (22 if len(label) < 2 else 16), 62 if len(label) < 2 else 44)
    else:
        middle = at({"block": BLOCKED, "turn": TURNING}[face], 44, 64, 50, extra='fill="#fff"')
    small = at(SIGNS[colour], 74, 19, 15, extra='fill="#fff"') if colour else ""
    name = f"c{colour}{len(face)}"
    return (f'<defs>{gradient(name, one, two, 60)}</defs><rect x="1" y="1" width="86" height="126" rx="13" fill="#fff"/><rect x="5" y="5" width="78" height="118" rx="9" fill="url(#{name})"/>'
            f'{shape}{middle}{corner}{small}<g transform="rotate(180 44 64)">{corner}{small}</g>')


def clash_back(wide: float = 88, high: float = 128) -> str:
    return (f'<g transform="scale({wide / 88} {high / 128})"><rect x="1" y="1" width="86" height="126" rx="13" fill="#fff"/><rect x="5" y="5" width="78" height="118" rx="9" fill="#1b1c36"/>'
            + four(44, 64, 66) + '<circle cx="44" cy="64" r="15" fill="#1b1c36"/>' + star(44, 65, 11, 4.6, fill=GOLD) + '</g>')


SHIP = ('<path d="M6 62h88c-3 14-9 22-18 26H22C13 84 8 74 6 62Z" fill="#e2e8f0"/><path d="M50 62h44c-3 14-9 22-18 26H46c6-8 6-18 4-26Z" fill="#94a3b8"/><path d="M26 62V48h42v14Z" fill="#cbd5e1"/>'
        '<path d="M36 48V34h22v14Z" fill="#f8fafc"/><path d="M45 34V14h4v20Z" fill="#64748b"/><path d="M49 14l16 5-16 6Z" fill="#ef4444"/><path d="M68 54h18v5H68ZM12 54h14v5H12Z" fill="#64748b"/>'
        '<circle cx="28" cy="72" r="3" fill="#0c4a6e"/><circle cx="42" cy="72" r="3" fill="#0c4a6e"/><circle cx="56" cy="72" r="3" fill="#0c4a6e"/><circle cx="70" cy="72" r="3" fill="#0c4a6e"/>')
HIT = star(50, 50, 48, 26, 9, fill="#f97316") + star(50, 50, 32, 16, 9, fill="#fde047") + star(50, 50, 15, 8, 9, fill="#fff")


def letters(word: str, marks: str, x: float, y: float, size: float) -> str:
    """Tiles of Word Guess: g is right, y elsewhere and anything else wrong."""
    return "".join(f'<rect x="{x + i * size * 1.1:.1f}" y="{y}" width="{size}" height="{size}" rx="{size * .18:.1f}" fill="{dict(g="#22a054", y="#d9a014").get(mark, "#474b6e")}"/>'
                   + text(letter, x + i * size * 1.1 + size / 2, y + size * .71, size * .6) for i, (letter, mark) in enumerate(zip(word, marks, strict=True)))


def banner(one: str, two: str, three: str) -> str:
    """A flag of no country, waving on its pole, in a box of 100."""
    wave = "M16 {0}C32 {1} 46 {2} 60 {0}S84 {2} 94 {0}V{3}C84 {4} 74 {5} 60 {3}S32 {4} 16 {3}Z"
    return "".join(f'<path d="{wave.format(y, y - 8, y + 8, y + 18, y + 10, y + 26)}" fill="{fill}"/>' for y, fill in ((14, one), (31, two), (48, three))) \
        + '<rect x="10" y="6" width="7" height="90" rx="3.5" fill="#f1f5f9"/><circle cx="13.5" cy="7" r="6" fill="#fde047"/>'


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
        case "baccarat":
            return (f'<g transform="translate(17 25) rotate(-9 20 28) scale(.38)">{card_shape(8 + 13)}</g>'
                    f'<g transform="translate(45 21) rotate(9 20 28) scale(.38)">{card_shape(12)}</g>'
                    '<rect x="25" y="68" width="50" height="19" rx="9.5" fill="#1b1c36"/>' + text("9 : 0", 50, 82, 14, GOLD))
        case "videopoker":
            return ('<rect x="13" y="16" width="74" height="54" rx="9" fill="#dbeafe"/><rect x="18" y="21" width="64" height="44" rx="5" fill="#172554"/>'
                    + "".join(f'<g transform="translate({22 + i * 19.5} 29) scale(.17)">{card_shape(card)}</g>' for i, card in enumerate((9, 10 + 13, 0)))
                    + '<path d="M17 74h66l6 12H11Z" fill="#93c5fd"/>' + "".join(
                        f'<circle cx="{x}" cy="80" r="3.6" fill="{fill}"/>' for x, fill in ((32, "#f43f5e"), (44, "#fbbf24"), (56, "#fbbf24"), (68, "#22c55e"))))
        case "tower":
            return at(turret(), 50, 51, 82)
        case "keno":
            return lotto(33, 36, 36, 7, "#f43f5e") + lotto(68, 41, 32, 23, "#fbbf24") + lotto(48, 70, 38, 40, "#22c55e")
        case "scratch":
            return ('<g transform="rotate(-8 50 50)"><rect x="17" y="21" width="66" height="58" rx="8" fill="#fffdf5"/>'
                    + "".join(at(SYMBOLS["seven"], x, 42, 16) for x in (31, 50))
                    + '<rect x="60" y="32" width="18" height="20" rx="4" fill="#94a3b8"/><path d="M61 47c4-4 5 2 9-3s5 1 8-4v8a4 4 0 0 1-4 4H64a4 4 0 0 1-3-2Z" fill="#fffdf5"/>'
                    '<rect x="24" y="59" width="52" height="12" rx="4" fill="#f59e0b"/></g>' + at(CHIP.replace("{0}", "#f43f5e"), 76, 72, 26))
        case "lottery":
            return at(ticket("124", "#fbcfe8", "#9d174d"), 54, 38, 66, 10) + at(ticket("777"), 46, 62, 74, -9)
        case "poker":
            return (f'<g transform="translate(18 15) rotate(-12 20 28) scale(.4)">{card_shape(0)}</g>'
                    f'<g transform="translate(43 15) rotate(10 20 28) scale(.4)">{card_shape(12 + 13)}</g>' + chip(33, 75, 25, VIOLET) + chip(55, 79, 25, CORAL, 30)
                    + chip(74, 73, 22, AMBER, 50))
        case "tictactoe":
            return ('<path d="M38 16v68M62 16v68M16 38h68M16 62h68" stroke="#ccfbf1" stroke-width="5" stroke-linecap="round"/>'
                    + at(cross(WHITE, "#115e59"), 26, 26, 20) + at(cross(WHITE, "#115e59"), 50, 50, 20) + at(cross(WHITE, "#115e59"), 74, 74, 20)
                    + at(ring(GOLD, "#b45309"), 74, 26, 21) + at(ring(GOLD, "#b45309"), 26, 50, 21))
        case "hangman":
            return ('<path d="M38 40 50 66M62 40 50 66M50 34v32" stroke="#e2e8f0" stroke-width="1.6"/>' + at(balloon("#fbbf24"), 50, 25, 32)
                    + at(balloon("#fb7185"), 32, 32, 30, -12) + at(balloon("#38bdf8"), 68, 32, 30, 12) + at(face("happy"), 50, 74, 36))
        case "counting":
            return steps(50, 84, 24, (34, 50, 22), 5) + "".join(
                text(n, x, y, 20, INK) for n, x, y in (("2", 24, 78), ("1", 50, 78), ("3", 76, 78))) + at(CROWN, 50, 23, 30)
        case "horserace":
            return (f'<g transform="translate(5 23) scale(.94)">{horse(0)}</g><path d="M8 80h84" stroke="#ecfccb" stroke-width="4" stroke-linecap="round"/>'
                    '<path d="M16 88h22M50 88h34" stroke="#ecfccb" stroke-width="3" stroke-linecap="round" opacity=".6"/>')
        case "colourclash":
            return "".join(f'<g transform="translate({x} {y}) rotate({turn} 22 32) scale(.5)">{clash_card(colour, face)}</g>'
                           for colour, face, x, y, turn in (("blue", "7", 12, 19, -18), ("yellow", "+2", 28, 15, 0), ("red", "4", 44, 19, 18)))
        case "battleship":
            return at(SHIP, 50, 46, 72) + '<path d="M8 80q10-8 21 0t21 0 21 0 21 0" stroke="#bae6fd" stroke-width="5" fill="none" stroke-linecap="round"/>' + at(HIT, 76, 28, 24)
        case "wordguess":
            return letters("WO", "gy", 20, 20, 28) + letters("RD", "xg", 20, 52, 28)
        case "flags":
            return at(banner("#f43f5e", "#fde047", "#8b5cf6"), 53, 50, 74)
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
        "horserace": ('<path d="M380 190h340M380 130h340M380 70h340" stroke="#fff" stroke-width="3" opacity=".3"/><rect x="676" y="0" width="12" height="220" fill="#fff" opacity=".75"/>'
                      + "".join(f'<g transform="translate({x} {y}) scale(1.5)">{horse(n, leg)}</g>' for n, x, y, leg in ((1, 424, 2, 1), (2, 528, 62, 0), (0, 458, 128, 3)))),
        "colourclash": "".join(f'<g transform="translate({438 + i * 46} {50 - abs(i - 2) * -9}) rotate({-22 + i * 11} 44 64) scale(1.1)">{clash_card(colour, face)}</g>'
                               for i, (colour, face) in enumerate((("blue", "turn"), ("green", "8"), ("", "joker"), ("yellow", "3"), ("red", "+2")))),
        "battleship": ("".join(f'<path d="M{410 + i * 44} 0v220M410 {i * 44}h310" stroke="#fff" stroke-width="1.5" opacity=".16"/>' for i in range(8)) + at(SHIP, 560, 92, 190)
                       + '<path d="M400 176q20-16 40 0t40 0 40 0 40 0 40 0 40 0 40 0 40 0V220H400Z" fill="#0369a1"/>' + at(HIT, 662, 54, 64)),
        "wordguess": letters("PLANE", "xygxx", 448, 20, 44) + letters("GLASS", "xxggx", 448, 76, 44) + letters("TOAST", "ggggg", 448, 132, 44),
        "flags": at(banner("#f43f5e", "#fde047", "#8b5cf6"), 480, 120, 150, -6) + at(banner("#fbbf24", "#2563eb", "#fbbf24"), 622, 112, 168, 5),
        "trivia": (at(f'<circle cx="50" cy="50" r="48" fill="#fff" opacity=".12"/>{text("?", 50, 76, 78, "#fde047")}', 585, 110, 190)
                   + text("?", 462, 92, 70, "#ddd6fe", extra='transform="rotate(-16 462 80)" opacity=".7"')
                   + text("!", 690, 190, 70, "#ddd6fe", extra='transform="rotate(14 690 180)" opacity=".7"')),
        "baccarat": "".join(f'<g transform="translate({x} {y}) rotate({turn} 50 70) scale(.95)">{shape}</g>' for x, y, turn, shape in (
            (440, 46, -12, card_shape(7 + 39)), (500, 38, -4, card_shape(0)), (580, 38, 5, card_shape(12 + 13)), (640, 48, 13, back_shape(100, 141)))),
        "videopoker": "".join(f'<g transform="translate({408 + i * 58} {58 - abs(i - 2) * -7}) rotate({-14 + i * 7} 42 60) scale(.8)">{card_shape(card)}</g>'
                              for i, card in enumerate((9 + 13, 10 + 13, 11 + 13, 12 + 13, 13))),
        "tower": (at(turret(), 585, 128, 250) + at(turret(), 462, 168, 130, 0, 'opacity=".45"') + at(turret(), 694, 172, 120, 0, 'opacity=".45"')),
        "keno": "".join(lotto(x, y, size, number, colour) for x, y, size, number, colour in (
            (448, 70, 74, 7, "#f43f5e"), (530, 128, 92, 23, "#fbbf24"), (614, 62, 84, 40, "#22c55e"), (668, 150, 76, 12, "#38bdf8"), (440, 172, 58, 31, "#a3e635"),
            (606, 186, 50, 5, "#ec4899"))),
        "scratch": ('<g transform="rotate(-6 570 110)"><rect x="436" y="34" width="262" height="158" rx="18" fill="#fffdf5"/>' + "".join(
            f'<rect x="{450 + i * 82}" y="50" width="72" height="84" rx="10" fill="{"#94a3b8" if i == 2 else "#fef3c7"}"/>'
            + ("" if i == 2 else at(SYMBOLS["gem"], 486 + i * 82, 92, 56)) for i in range(3))
            + '<path d="M616 118c14-16 20 6 36-12s22 4 32-10v28a10 10 0 0 1-10 10H624a10 10 0 0 1-9-8Z" fill="#fef3c7"/>'
            '<rect x="450" y="146" width="236" height="32" rx="10" fill="#f59e0b"/>' + text("3 × THE SAME WINS", 568, 168, 17, "#451a03") + "</g>"),
        "lottery": (at(ticket("042", "#fbcfe8", "#9d174d"), 600, 76, 190, 12) + at(ticket("124", "#bae6fd", "#075985"), 520, 110, 190, -4)
                    + at(ticket("777"), 590, 152, 200, -12)),
        "poker": (f'<g transform="translate(452 30) rotate(-10 52 74) scale(1.02)">{card_shape(0)}</g><g transform="translate(536 28) rotate(8 52 74) scale(1.02)">'
                  f'{card_shape(12 + 13)}</g>' + "".join(chip(672, 182 - i * 13, 62, colour, i * 20) for i, colour in enumerate((VIOLET, CORAL, AMBER, TEAL, VIOLET)))
                  + chip(430, 186, 52, CORAL, 30)),
        "tictactoe": ('<path d="M526 22v180M602 22v180M456 72h216M456 146h216" stroke="#ccfbf1" stroke-width="9" stroke-linecap="round" opacity=".8"/>' + "".join(
            at(cross(WHITE, "#115e59") if kind else ring(GOLD, "#b45309"), x, y, 52) for x, y, kind in (
                (488, 40, 1), (564, 109, 1), (640, 180, 1), (564, 40, 0), (488, 180, 0), (640, 109, 0)))),
        "hangman": ("".join(f'<path d="M{x} {y + 30} 572 128" stroke="#e2e8f0" stroke-width="2"/>' for x, y in ((470, 62), (522, 44), (580, 36), (636, 50), (682, 76)))
                    + "".join(at(balloon(BALLOONS[i]), x, y, 74) for i, (x, y) in enumerate(((470, 62), (682, 76), (522, 44), (636, 50), (580, 36))))
                    + at(face("happy"), 572, 164, 104)),
        "counting": (steps(570, 236, 84, (96, 138, 70), 8, 12) + "".join(text(n, x, y, 46, INK) for n, x, y in (("2", 482, 192), ("1", 570, 156), ("3", 658, 212)))
                     + at(CROWN, 570, 60, 62) + "".join(text(n, x, y, size, WHITE, extra=f'opacity=".3" transform="rotate({turn} {x} {y})"')
                                                        for n, x, y, size, turn in (("98", 432, 70, 40, -12), ("99", 500, 104, 34, 8), ("100", 682, 76, 40, 10)))),
        "lobby": "".join(at(logo(name), 396 + i % 7 * 46 + (i > 20) * 69, 40 + i // 7 * 46, 40) for i, name in enumerate(NAMES)),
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
            '<textPath href="#arc" startOffset="50%">GET CLOSE TO 21 · DEALER STANDS ON 17</textPath></text>')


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


def baccarat_table() -> str:
    parts = [f'<defs><radialGradient id="felt" cy=".35" r=".8"><stop stop-color="#9a5b12"/><stop offset="1" stop-color="#3b1d06"/></radialGradient></defs>'
             f'<rect width="{W}" height="{H}" fill="#1f1005"/><rect x="9" y="9" width="{W - 18}" height="{H - 18}" rx="26" fill="url(#felt)" stroke="#d9a441" stroke-width="2"/>']
    for (x, y), name in zip(layout.BACCARAT_AT, ("PLAYER", "BANKER"), strict=True):
        parts.append(f'<rect x="{x - 14}" y="40" width="308" height="300" rx="22" fill="#000" opacity=".24"/>' + text(name, x + 140, 82, 26, GOLD, extra='letter-spacing="4"'))
        parts += [f'<rect x="{x + i * 97}" y="{y}" width="86" height="122" rx="10" fill="none" stroke="#fff" stroke-opacity=".16" stroke-width="2" stroke-dasharray="6 6"/>' for i in range(3)]
    return "".join(parts)


def video_table() -> str:
    return (f'<defs>{gradient("g", "#1e3a8a", "#0b1030", 60)}{glow("l", SKY, .3)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/>'
            f'<circle cx="360" cy="290" r="300" fill="url(#l)"/>{sky(61, W, H, 30)}<rect x="18" y="14" width="{W - 36}" height="178" rx="20" fill="#000" opacity=".36"/>'
            '<rect x="534" y="208" width="168" height="174" rx="20" fill="#000" opacity=".3"/>')


def tower_scene() -> str:
    x, y = layout.TOWER_AT
    wide, top = layout.TOWER_WIDE, y - 7 * layout.FLOOR
    bricks = "".join(f'<rect x="{x - 10 + (i * 61 + j * 30) % (wide - 24)}" y="{top - 4 + j * 42}" width="26" height="6" rx="2" fill="#fff" opacity=".07"/>' for i in range(5) for j in range(8))
    return (f'<defs>{gradient("g", "#7c2d12", "#1c0a24", 70)}{glow("l", "#fb923c", .5)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/>'
            f'<circle cx="520" cy="60" r="260" fill="url(#l)"/>{sky(71, W, 220, 40)}<path d="M{x - 14} 400V{top - 14}h{wide + 28}V400Z" fill="#431407"/>'
            + "".join(f'<rect x="{x - 14 + i * 52}" y="{top - 32}" width="32" height="22" rx="3" fill="#431407"/>' for i in range(7)) + bricks
            + f'<rect x="18" y="20" width="236" height="360" rx="24" fill="#000" opacity=".3"/>{at(turret(), 60, 64, 62)}' + text("Tower", 96, 76, 30, anchor="start"))


def door(kind: str, doors: int) -> str:
    _, _, wide = layout.door(doors, 0, 0)
    high, middle = layout.FLOOR - 6, wide / 2
    fill, edge = {"closed": ("#7c4a2d", "#57301a"), "next": ("#fb923c", "#c2410c"), "safe": ("#15803d", "#14532d"), "trap": ("#e11d48", "#881337"),
                  "ghost": ("#4a2a1a", "#381d10"), "hole": ("#4a1326", "#380d1c")}[kind]
    inside = {"closed": f'<circle cx="{middle}" cy="{high / 2 - 1}" r="4" fill="#fff" opacity=".25"/>',
              "next": text("?", middle, high / 2 + 7, 21), "safe": at('<path d="m18 52 22 22 42-46" stroke="#fff" stroke-width="15" fill="none" stroke-linecap="round" stroke-linejoin="round"/>', middle, high / 2 - 1, 24),
              "trap": star(middle, high / 2 - 1, 16, 9, 9, fill=AMBER) + at(BOMB, middle, high / 2 - 1, 23), "ghost": "",
              "hole": at(BOMB, middle, high / 2 - 1, 22, 0, 'opacity=".6"')}[kind]
    return f'<rect width="{wide}" height="{high}" rx="9" fill="{edge}"/><rect width="{wide}" height="{high - 4}" rx="9" fill="{fill}"/>{inside}'


def keno_board(kind: str) -> str:
    one, two, ink = {"plain": ("#3b3f78", "#2b2e5e", "#c7cbf5"), "picked": ("#fbbf24", "#b45309", "#451a03"), "drawn": ("#64748b", "#475569", "#e2e8f0"),
                     "hit": ("#22c55e", "#15803d", "#ffffff")}[kind]
    parts = [f'<rect width="{W}" height="{H}" fill="#1a1b3d"/><rect x="14" y="14" width="488" height="372" rx="22" fill="#111230"/>'
             '<rect x="514" y="14" width="192" height="372" rx="22" fill="#252856"/>' + text("KENO", 610, 54, 27, GOLD, extra='letter-spacing="5"')]
    size = layout.BALL
    for number in range(1, 41):
        x, y = layout.ball(number)
        parts.append(f'<rect x="{x}" y="{y}" width="{size}" height="{size}" rx="16" fill="{two}"/><rect x="{x}" y="{y}" width="{size}" height="{size - 5}" rx="16" fill="{one}"/>'
                     + (f'<rect x="{x + 2}" y="{y + 1}" width="{size - 4}" height="{size - 8}" rx="14" fill="none" stroke="{GOLD}" stroke-width="3"/>' if kind == "hit" else "")
                     + text(str(number), x + size / 2, y + 33, 22, ink))
    return "".join(parts)


def scratch_card() -> str:
    x, y = layout.FOILS_AT
    rows = "".join(at(SYMBOLS[key], 536, 84 + i * 42, 30) + text("3×", 560, 91 + i * 42, 15, "#92400e", "start")
                   + text(f"×{pays // 100}", 688, 92 + i * 42, 20, "#b45309" if i else RED, "end") for i, (key, (pays, _)) in enumerate(scratch.PRIZES.items()))
    return (f'<defs>{gradient("g", "#fde047", "#f97316", 40)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/>'
            + "".join(f'<path d="M360 200 {360 + 700 * math.cos(a * math.pi / 8):.0f} {200 + 700 * math.sin(a * math.pi / 8):.0f} {360 + 700 * math.cos((a + .5) * math.pi / 8):.0f} '
                      f'{200 + 700 * math.sin((a + .5) * math.pi / 8):.0f}Z" fill="#fff" opacity=".13"/>' for a in range(16))
            + f'<rect x="{x - 16}" y="{y - 14}" width="452" height="324" rx="20" fill="#7c2d12"/>' + text("LUCKY NINE", 246, 46, 30, "#7c2d12", extra='letter-spacing="3"')
            + '<rect x="496" y="18" width="208" height="364" rx="20" fill="#fffdf5"/>' + text("FIND THREE", 600, 50, 17, "#92400e", extra='letter-spacing="2"') + rows)


def foil(name: str | None) -> str:
    wide, high = layout.FOIL
    if name:
        return f'<rect width="{wide}" height="{high}" rx="12" fill="#fffdf5"/>{at(SYMBOLS[name], wide / 2, high / 2, 66)}'
    return (f'<defs>{gradient("f", "#cbd5e1", "#64748b", 30)}</defs><rect width="{wide}" height="{high}" rx="12" fill="url(#f)"/>'
            + "".join(f'<path d="M{i * 22 - 30} {high}l40-{high}" stroke="#fff" stroke-opacity=".16" stroke-width="7"/>' for i in range(8))
            + star(wide / 2, high / 2, 21, 9, fill="#fff", opacity=".6"))


def lottery_scene(winners: bool) -> str:
    base = (f'<defs>{gradient("g", "#9d174d", "#2e1065", 40)}{glow("l", "#f9a8d4", .4)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/>'
            f'<circle cx="{360 if winners else 540}" cy="180" r="280" fill="url(#l)"/>{sky(81, W, H, 50)}')
    if winners:
        steps = "".join(f'<rect x="{x}" y="{y}" width="190" height="{400 - y}" rx="14" fill="{fill}"/>' + text(str(n), x + 95, y + 62, 46, "#fff", extra='opacity=".9"')
                        for x, y, fill, n in ((65, 272, "#64748b", 2), (265, 232, "#d97706", 1), (465, 300, "#92400e", 3)))
        return base + steps + text("THE WINNERS", 360, 46, 27, GOLD, extra='letter-spacing="5"')
    balls = "".join(lotto(x, y, 50, n, c) for x, y, n, c in ((498, 240, 7, "#f43f5e"), (546, 258, 23, "#fbbf24"), (594, 240, 12, "#22c55e"), (522, 198, 40, "#38bdf8"), (572, 196, 5, "#a78bfa"),
                                                          (546, 148, 31, "#fb923c"), (484, 170, 18, "#a3e635"), (610, 176, 36, "#ec4899")))
    return (base + '<path d="M470 352h152l20 32H450Z" fill="#be185d"/><rect x="520" y="300" width="52" height="58" fill="#9d174d"/>'
            f'<circle cx="546" cy="192" r="128" fill="#fff" opacity=".12"/>{balls}<circle cx="546" cy="192" r="128" fill="none" stroke="#fff" stroke-opacity=".75" stroke-width="7"/>'
            '<path d="M454 128a110 110 0 0 1 52-46" fill="none" stroke="#fff" stroke-opacity=".7" stroke-width="9" stroke-linecap="round"/>'
            '<rect x="24" y="24" width="372" height="352" rx="26" fill="#000" opacity=".3"/>' + at(ticket("777"), 80, 76, 92, -9) + text("Lottery", 140, 88, 36, anchor="start"))


def poker_table() -> str:
    return (f'<defs><radialGradient id="felt" cy=".4" r=".7"><stop stop-color="#0f8a63"/><stop offset="1" stop-color="#064032"/></radialGradient>{gradient("g", "#1e1b3a", "#0b0c1d", 70)}</defs>'
            f'<rect width="{W}" height="{H}" fill="url(#g)"/><rect x="62" y="42" width="596" height="316" rx="158" fill="#3d210b"/><rect x="70" y="48" width="580" height="304" rx="152" fill="#8a5a2b"/>'
            '<rect x="82" y="60" width="556" height="280" rx="140" fill="url(#felt)"/><rect x="104" y="82" width="512" height="236" rx="118" fill="none" stroke="#fff" stroke-opacity=".12" stroke-width="2.5"/>'
            + "".join(f'<rect x="{layout.BOARD_AT[0] + i * layout.BOARD_STEP}" y="{layout.BOARD_AT[1]}" width="{layout.SMALL_CARD[0]}" height="{layout.SMALL_CARD[1]}" rx="6" fill="#000" opacity=".16"/>' for i in range(5)))


def poker_hand() -> str:
    return (f'<defs>{gradient("g", "#0f8a63", "#06281f", 50)}</defs><rect width="{W}" height="250" fill="url(#g)"/>{sky(91, W, 250, 20)}'
            '<rect x="356" y="26" width="340" height="198" rx="22" fill="#000" opacity=".28"/>')


def marks_board() -> str:
    (x, y), step, size = layout.MARKS_AT, layout.MARK_STEP, layout.MARK
    return (f'<defs>{gradient("g", "#115e59", "#0b1226", 60)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/>{sky(101, W, H, 40)}' + "".join(
        f'<rect x="{x + c * step}" y="{y + r * step}" width="{size}" height="{size}" rx="20" fill="#042f2e"/><rect x="{x + c * step}" y="{y + r * step}" width="{size}" height="{size - 6}" rx="20" '
        f'fill="#134e4a"/>' for c in range(3) for r in range(3)))


def counting_podium() -> str:
    """The steps get their names and pictures later."""
    rng = random.Random(7)  # noqa: S311
    confetti = "".join(f'<rect x="{rng.uniform(0, W):.0f}" y="{rng.uniform(0, 300):.0f}" width="9" height="5" rx="1.5" fill="{rng.choice(BALLOONS)}" '
                       f'opacity=".8" transform="rotate({rng.uniform(0, 180):.0f} {rng.uniform(0, W):.0f} 150)"/>' for _ in range(80))
    parts = []
    for (x, top), (one, two), n, wide in zip(layout.PODIUM_AT, (("#fbbf24", "#b45309"), ("#94a3b8", "#475569"), ("#d97706", "#7c2d12")), "123", (210, 200, 200), strict=True):
        parts.append(f'<defs>{gradient(f"s{n}", one, two, 90)}</defs><rect x="{x - wide / 2}" y="{top}" width="{wide}" height="{layout.PODIUM_HIGH + 20 - top}" rx="14" fill="url(#s{n})"/>'
                     f'<rect x="{x - wide / 2}" y="{top}" width="{wide}" height="9" rx="4.5" fill="#fff" opacity=".35"/>')
    return (f'<defs>{gradient("g", "#a21caf", "#2e1065", 75)}{glow("l", "#fde68a", .5)}</defs><rect width="{W}" height="{layout.PODIUM_HIGH}" fill="url(#g)"/>'
            f'<circle cx="360" cy="170" r="300" fill="url(#l)"/>' + "".join(f'<path d="M360 170 {360 + 620 * math.cos(a * math.pi / 9):.0f} {170 + 620 * math.sin(a * math.pi / 9):.0f} '
            f'{360 + 620 * math.cos((a + .5) * math.pi / 9):.0f} {170 + 620 * math.sin((a + .5) * math.pi / 9):.0f}Z" fill="#fff" opacity=".045"/>' for a in range(18)) + confetti + "".join(parts))


def counting_board() -> str:
    return (f'<defs>{gradient("g", "#a21caf", "#2e1065", 60)}{glow("l", "#f0abfc", .4)}</defs><rect width="{W}" height="290" fill="url(#g)"/>'
            f'<circle cx="590" cy="120" r="240" fill="url(#l)"/>{sky(111, W, 290, 30)}' + steps(584, 306, 74, (90, 132, 66), 8, 11)
            + "".join(text(n, x, y, 42, INK) for n, x, y in (("2", 506, 266), ("1", 584, 228), ("3", 662, 284))) + at(CROWN, 584, 132, 62))


def counting_again() -> str:
    """A tower of numbers that fell over, next to a new 1."""
    def block(number, x, y, size, turn, fill, ink=INK):
        return (f'<g transform="translate({x} {y}) rotate({turn})"><rect x="{-size / 2}" y="{-size / 2}" width="{size}" height="{size}" rx="{size * .2}" fill="{fill}"/>'
                f'<rect x="{-size / 2}" y="{size * .32}" width="{size}" height="{size * .18}" rx="{size * .09}" fill="#000" opacity=".14"/>{text(number, 0, size * .17, size * .5, ink)}</g>')
    return (f'<defs>{gradient("g", "#be185d", "#2e1065", 60)}{glow("l", "#f9a8d4", .4)}</defs><rect width="{W}" height="290" fill="url(#g)"/>'
            f'<circle cx="590" cy="130" r="240" fill="url(#l)"/>{sky(112, W, 290, 30)}<path d="M0 262h720v28H0Z" fill="#000" opacity=".22"/>'
            + block("4", 684, 232, 54, 14, "#a78bfa") + block("3", 630, 236, 52, -24, "#5eead4") + block("5", 664, 178, 50, 38, "#fdba74")
            + block("2", 690, 90, 46, -30, "#93c5fd") + block("6", 616, 118, 42, 20, "#fda4af")
            + "".join(f'<path d="M{x} {y}l{dx} {dy}" stroke="#fff" stroke-width="4" stroke-linecap="round" opacity=".5"/>' for x, y, dx, dy in ((648, 62, 6, -20), (588, 82, -8, -18), (712, 138, 2, -20)))
            + '<path d="M518 184v-84" stroke="#e2e8f0" stroke-width="6" stroke-linecap="round"/><path d="M521 100h50l-13 17 13 17h-50Z" fill="#4ade80"/>'
            + block("1", 518, 222, 80, 0, "#fde047"))


def balloon_sky() -> str:
    cloud = '<path d="M20 64a16 16 0 0 1 4-31 22 22 0 0 1 42-5 17 17 0 0 1 16 36Z" fill="#fff"/>'
    return (f'<defs>{gradient("g", "#38bdf8", "#1e3a8a", 80)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/>'
            + at(cloud, 60, 330, 130, 0, 'opacity=".25"') + at(cloud, 640, 60, 150, 0, 'opacity=".2"') + at(cloud, 330, 360, 120, 0, 'opacity=".18"')
            + '<path d="M0 372q120-22 240-4t250-6 230 8v40H0Z" fill="#166534"/><rect x="262" y="24" width="436" height="318" rx="26" fill="#0b1030" opacity=".5"/>')


def track() -> str:
    """Six lanes. The grass has one flat colour, because the horses are drawn on it with the same one."""
    top, lane, finish = layout.LANE_TOP, layout.LANE, layout.FINISH_AT
    crowd = "".join(f'<circle cx="{8 + i * 15 % W}" cy="{17 + i * 7 % 3 * 6}" r="6" fill="{BALLOONS[i * 5 % 7]}" opacity=".8"/>' for i in range(48))
    lanes = "".join(f'<rect x="0" y="{top + i * lane}" width="{W}" height="{lane}" fill="{GRASS}"/><rect x="0" y="{top + i * lane - 1}" width="{W}" height="2" fill="#d9f99d"/>'
                    + f'<circle cx="22" cy="{top + (i + .5) * lane}" r="14" fill="{COATS[i][2]}"/>' + text(str(i + 1), 22, top + (i + .5) * lane + 6, 17, INK if i in (2, 4) else WHITE) for i in range(6))
    squares = "".join(f'<rect x="{finish + c * 8}" y="{top + r * 8}" width="8" height="8" fill="{"#fff" if (c + r) % 2 else INK}"/>' for c in range(2) for r in range(42))
    return (f'<rect width="{W}" height="{H}" fill="#365314"/><rect width="{W}" height="44" fill="#1e293b"/>{crowd}<rect y="40" width="{W}" height="9" fill="#f8fafc"/>'
            f'{lanes}<rect y="{top + 6 * lane - 1}" width="{W}" height="2" fill="#d9f99d"/>{squares}')


GRASS = "#4d7c0f"


def sea_squares(x: int, y: int, size: int) -> str:
    return "".join(f'<rect x="{x + c * size + 1}" y="{y + r * size + 1}" width="{size - 2}" height="{size - 2}" rx="5" fill="{"#0369a1" if (c + r) % 2 else "#075985"}"/>' for c in range(8) for r in range(8))


def seas() -> str:
    return (f'<defs>{gradient("g", "#0c4a6e", "#0b1030", 70)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/>{sky(121, W, H, 40)}'
            + "".join(f'<rect x="{x - 30}" y="{y - 78}" width="316" height="376" rx="18" fill="#000" opacity=".25"/>' + sea_squares(x, y, layout.FIELD_OF_SEA) for x, y in layout.SEAS_AT))


def own_sea() -> str:
    x, y = layout.FLEET_AT
    return (f'<defs>{gradient("g", "#0c4a6e", "#0b1030", 70)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/>{sky(122, W, H, 40)}{sea_squares(x, y, layout.FLEET_FIELD)}'
            + at(SHIP, 92, 300, 110) + at(SHIP, 630, 110, 80))


def clash_table(high: int) -> str:
    burst = "".join(f'<path d="M360 {high / 2} {360 + 600 * math.cos(a * math.pi / 8):.0f} {high / 2 + 600 * math.sin(a * math.pi / 8):.0f} {360 + 600 * math.cos((a + .5) * math.pi / 8):.0f} '
                    f'{high / 2 + 600 * math.sin((a + .5) * math.pi / 8):.0f}Z" fill="#fff" opacity=".04"/>' for a in range(16))
    return f'<defs>{gradient("g", "#9f1239", "#2e1065", 50)}{glow("l", "#fb923c", .4)}</defs><rect width="{W}" height="{high}" fill="url(#g)"/>{burst}<circle cx="360" cy="{high / 2}" r="280" fill="url(#l)"/>'


def direction(way: int) -> str:
    """Two arrows around the cards in the middle."""
    shape = ('<path d="M34 92A150 104 0 0 1 306 84" fill="none" stroke="#fff" stroke-width="7" stroke-linecap="round" opacity=".55"/><path d="m288 88 24 12 4-27Z" fill="#fff" opacity=".8"/>')
    turned = f'{shape}<g transform="rotate(180 170 130)">{shape}</g>'
    return turned if way > 0 else f'<g transform="translate(340 0) scale(-1 1)">{turned}</g>'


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
        self.page = browser.new_page(viewport={"width": W, "height": layout.PODIUM_HIGH})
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


def baccarat_cards(paint: Painter):
    wide, high = layout.CARD_SMALLER
    images = {"baccarat/table": paint.draw(baccarat_table(), W, H)}
    behind = f'<rect width="{wide}" height="{high}" fill="#5a320c"/>'
    for card in cards.DECK:
        images[f"baccarat/{card}"] = paint.draw(behind + card_shape(card, wide, high), wide, high)
    images["baccarat/back"] = paint.draw(behind + back_shape(wide, high), wide, high)
    save_together(images)


def poker_parts(paint: Painter):
    save(paint.draw(poker_table(), W, H), "poker/table")
    save(paint.draw(poker_hand(), W, 250), "poker/hand")
    save(paint.draw(video_table(), W, H), "videopoker/table")
    wide, high = layout.SMALL_CARD
    for card in cards.DECK:
        save(paint.draw(small_card(card), wide, high), f"smallcards/{card}", 32)
    save(paint.draw(back_shape(wide, high), wide, high), "smallcards/back", 32)
    button = '<circle cx="13" cy="13" r="12" fill="#fff"/><circle cx="13" cy="13" r="10" fill="none" stroke="#1b1c36" stroke-width="1.5"/>' + text("D", 13, 18.5, 15, INK)
    save(paint.draw(button, 26, 26), "poker/dealer", 32)


def tower(paint: Painter):
    save(paint.draw(tower_scene(), W, H), "tower/scene")
    for doors in (2, 3, 4):
        for kind in ("closed", "next", "safe", "trap", "ghost", "hole"):
            save(paint.draw(door(kind, doors), layout.door(doors, 0, 0)[2], layout.FLOOR - 6), f"tower/{kind}{doors}", 48)


def keno(paint: Painter):
    save_together({f"keno/{kind}": paint.draw(keno_board(kind), W, H) for kind in ("plain", "picked", "drawn", "hit")}, 250)


def scratch_cards(paint: Painter):
    save(paint.draw(scratch_card(), W, H), "scratch/card")
    save(paint.draw(foil(None), *layout.FOIL), "scratch/foil", 64)
    for name in scratch.PRIZES:
        save(paint.draw(foil(name), *layout.FOIL), f"scratch/{name}", 64)


def lottery(paint: Painter):
    save(paint.draw(lottery_scene(False), W, H), "lottery/pot")
    save(paint.draw(lottery_scene(True), W, H), "lottery/winners")


def marks(paint: Painter):
    save(paint.draw(marks_board(), W, H), "tictactoe/board")
    size = layout.MARK
    for index, shape in enumerate((cross(), ring())):
        save(paint.draw(at(shape, size / 2, size / 2, 84), size, size), f"tictactoe/mark{index}", 48)


def balloons(paint: Painter):
    save(paint.draw(balloon_sky(), W, H), "hangman/sky")
    for index, colour in enumerate(BALLOONS):
        save(paint.draw(at(balloon(colour), 35, 35, 66), 70, 70), f"hangman/balloon{index}", 48)
    for mood in ("happy", "sad"):
        save(paint.draw(at(face(mood), 55, 55, 104), 110, 110), f"hangman/{mood}", 64)


def counting(paint: Painter):
    save(paint.draw(counting_podium(), W, layout.PODIUM_HIGH), "counting/podium")
    save(paint.draw(counting_board(), W, 290), "counting/board")
    save(paint.draw(counting_again(), W, 290), "counting/again")
    save(paint.draw(at(CROWN, 22, 22, 42), 44, 44), "counting/crown", 48)


def race(paint: Painter):
    """The horses stand on the colour of the lanes, which the plugin takes for the empty part."""
    wide, high = layout.HORSE
    images = {"horserace/track": paint.draw(track(), W, H)}
    for index in range(len(COATS)):
        for leg in range(4):
            images[f"horserace/{index}-{leg}"] = paint.draw(f'<rect width="{wide}" height="{high}" fill="{GRASS}"/>{horse(index, leg)}', wide, high)
    save_together(images)


def battle(paint: Painter):
    save(paint.draw(seas(), W, H), "battleship/seas")
    save(paint.draw(own_sea(), W, H), "battleship/fleet")
    save(paint.draw(at(HIT, 14, 14, 28), 28, 28), "battleship/hit", 32)


def clash_cards(paint: Painter):
    save(paint.draw(clash_table(H), W, H), "colourclash/table")
    save(paint.draw(clash_table(280), W, 280), "colourclash/hand")
    wide, high = layout.CLASH_CARD
    for colour, face in {(card.colour, card.face) for card in colourclash.DECK} | {
            (colour, face) for colour in CLASH for face in (colourclash.JOKER, colourclash.THREE)}:
        save(paint.draw(clash_card(colour, face), wide, high), f"colourclash/{colour or 'any'}-{face.replace('+', 'plus')}", 64)
    save(paint.draw(clash_back(), wide, high), "colourclash/back", 64)
    save(paint.draw(clash_back(*layout.CLASH_SMALL), *layout.CLASH_SMALL), "colourclash/tiny", 32)
    for way in (1, -1):
        save(paint.draw(direction(way), 340, 260), f"colourclash/way{way}", 32)


def words(paint: Painter):
    save(paint.draw(f'<defs>{gradient("g", "#14532d", "#0b1226", 60)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/>{sky(131, W, H, 50)}'
                    '<rect x="18" y="10" width="330" height="380" rx="20" fill="#000" opacity=".28"/>', W, H), "wordguess/board")


def flags(paint: Painter):
    """The flags themselves come from flag-icons, see games/assets/flags/LICENSE.txt."""
    (x, y), (wide, high) = layout.FLAG_AT, layout.FLAG
    save(paint.draw(f'<defs>{gradient("g", "#38bdf8", "#4338ca", 50)}{glow("l", WHITE, .35)}</defs><rect width="{W}" height="{H}" fill="url(#g)"/><circle cx="360" cy="200" r="340" fill="url(#l)"/>'
                    f'{sky(141, W, H, 40)}<rect x="{x - 4}" y="{y + 4}" width="{wide + 16}" height="{high + 14}" rx="16" fill="#0b1030" opacity=".35"/>'
                    f'<rect x="{x - 10}" y="{y - 10}" width="{wide + 20}" height="{high + 20}" rx="14" fill="#fff"/>', W, H), "flags/wall")
    if FLAGS is None:
        print("The flags were left as they are. Give the folder of flag-icons with --flags to draw them.")
        return
    for flag in countries.all_flags():
        shape = (FLAGS / "flags" / "4x3" / f"{flag.code}.svg").read_text(encoding="utf-8")
        address = base64.b64encode(shape.encode()).decode()
        paint.page.evaluate("address => { const image = new Image(); image.src = address; return image.decode(); }", f"data:image/svg+xml;base64,{address}")
        save(paint.draw(f'<rect width="{wide}" height="{high}" fill="#e2e8f0"/><image href="data:image/svg+xml;base64,{address}" width="{wide}" height="{high}"/>', wide, high), f"flags/{flag.code}", 48)
    (ASSETS / "flags" / "LICENSE.txt").write_text(
        "The flags in this folder were drawn from flag-icons (https://github.com/lipis/flag-icons).\n\n"
        + (FLAGS / "LICENSE").read_text(encoding="utf-8"), encoding="utf-8")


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
    "crash": crash, "mines": mines, "plinko": plinko_boards, "connect4": connect, "rps": hands, "baccarat": baccarat_cards, "poker": poker_parts, "tower": tower, "keno": keno, "scratch": scratch_cards,
    "lottery": lottery, "tictactoe": marks, "hangman": balloons, "counting": counting, "horserace": race,
    "battleship": battle, "colourclash": clash_cards, "wordguess": words, "flags": flags, "page": page_logos,
}
FLAGS: Path | None = None        # Where flag-icons is, from --flags.


def main() -> int:
    parser = argparse.ArgumentParser(description="Draw the pictures of the Games plugin.")
    parser.add_argument("parts", nargs="*", metavar="part", help=f"any of: {', '.join(PARTS)}")
    parser.add_argument("--chromium", help="a Chromium to use instead of Playwright's own")
    parser.add_argument("--flags", type=Path, help="the unpacked npm package flag-icons, only needed to draw the flags")
    args = parser.parse_args()
    global FLAGS
    FLAGS = args.flags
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
