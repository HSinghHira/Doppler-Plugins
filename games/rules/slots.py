"""Slots: three reels with three symbols each, and five lines that can win."""

from dataclasses import dataclass
from itertools import product


@dataclass(frozen=True)
class Symbol:
    name: str
    weight: int     # How often it comes, out of TOTAL.
    pays: int       # For three in a line, in hundredths of the bet.


WILD = "star"
SYMBOLS = {
    "star": Symbol("Star", 1, 10_000),
    "seven": Symbol("Seven", 2, 5_000),
    "gem": Symbol("Gem", 3, 2_000),
    "bell": Symbol("Bell", 4, 1_000),
    "clover": Symbol("Clover", 6, 400),
    "lemon": Symbol("Lemon", 9, 200),
    "cherry": Symbol("Cherry", 11, 100),
}
TOTAL = sum(symbol.weight for symbol in SYMBOLS.values())
# Each line as the row it crosses on the three reels.
LINES = ((1, 1, 1), (0, 0, 0), (2, 2, 2), (0, 1, 2), (2, 1, 0))


def spin(rng) -> list[list[str]]:
    """Three reels, each with its symbols from top to bottom."""
    names, weights = list(SYMBOLS), [symbol.weight for symbol in SYMBOLS.values()]
    return [rng.choices(names, weights, k=3) for _ in range(3)]


def line_pays(symbols) -> tuple[str, int] | None:
    """Which symbol wins on a line, and how much. The star stands for any other."""
    others = {symbol for symbol in symbols if symbol != WILD}
    if len(others) > 1:
        return None
    winner = others.pop() if others else WILD
    return winner, SYMBOLS[winner].pays


def wins(reels) -> list[tuple[int, str, int]]:
    """The lines that won, as their number, symbol and multiplier."""
    found = []
    for index, rows in enumerate(LINES):
        if won := line_pays([reels[reel][row] for reel, row in enumerate(rows)]):
            found.append((index, *won))
    return found


def returned() -> float:
    """The share of all bets that goes back to the players."""
    share = 0.0
    for line in product(SYMBOLS, repeat=3):
        if won := line_pays(line):
            chance = 1.0
            for symbol in line:
                chance *= SYMBOLS[symbol].weight / TOTAL
            share += chance * won[1]
    return share * len(LINES) / 100
