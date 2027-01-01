"""Plinko: a ball falls through 12 rows of pegs, left or right at each of them."""

from math import comb

ROWS = 12
# From the outermost slot to the middle, in hundredths.
TABLES = {
    "low": (900, 300, 160, 130, 110, 100, 50),
    "medium": (3000, 800, 400, 200, 110, 60, 30),
    "high": (15000, 2400, 800, 200, 70, 20, 20),
}
RISKS = {"low": "Low risk", "medium": "Medium risk", "high": "High risk"}


def slots(risk: str) -> tuple[int, ...]:
    half = TABLES[risk]
    return half + half[-2::-1]


def drop(rng) -> list[int]:
    """0 for left and 1 for right, in each row. Their sum is the slot."""
    return [rng.randrange(2) for _ in range(ROWS)]


def returned(risk: str) -> float:
    """The share of all bets that goes back to the players."""
    return sum(comb(ROWS, slot) * worth for slot, worth in enumerate(slots(risk))) / 2 ** ROWS / 100
