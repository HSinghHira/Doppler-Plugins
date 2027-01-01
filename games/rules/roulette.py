"""European roulette, with a single zero."""

from dataclasses import dataclass

# The order of the numbers around the wheel.
WHEEL = (0, 32, 15, 19, 4, 21, 2, 25, 17, 34, 6, 27, 13, 36, 11, 30, 8, 23, 10, 5, 24, 16, 33, 1, 20, 14, 31, 9, 22, 18,
         29, 7, 28, 12, 35, 3, 26)
RED = frozenset((1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36))
MAX_CHIPS = 12


@dataclass(frozen=True)
class Spot:
    """Something to bet on."""

    name: str
    numbers: frozenset
    pays: int       # How often the bet comes on top of itself.


_ALL = range(1, 37)
SPOTS = {
    "red": Spot("Red", RED, 1),
    "black": Spot("Black", frozenset(_ALL) - RED, 1),
    "even": Spot("Even", frozenset(n for n in _ALL if n % 2 == 0), 1),
    "odd": Spot("Odd", frozenset(n for n in _ALL if n % 2), 1),
    "low": Spot("1 to 18", frozenset(range(1, 19)), 1),
    "high": Spot("19 to 36", frozenset(range(19, 37)), 1),
    "dozen1": Spot("1 to 12", frozenset(range(1, 13)), 2),
    "dozen2": Spot("13 to 24", frozenset(range(13, 25)), 2),
    "dozen3": Spot("25 to 36", frozenset(range(25, 37)), 2),
    "column1": Spot("Bottom row", frozenset(range(1, 37, 3)), 2),
    "column2": Spot("Middle row", frozenset(range(2, 37, 3)), 2),
    "column3": Spot("Top row", frozenset(range(3, 37, 3)), 2),
    **{f"n{n}": Spot(f"Number {n}", frozenset((n,)), 35) for n in range(37)},
}
OUTSIDE = tuple(key for key in SPOTS if not (key[0] == "n" and key[1:].isdigit()))


def color(number: int) -> str:
    return "green" if number == 0 else "red" if number in RED else "black"


def spin(rng) -> int:
    return rng.randrange(37)


def payout(bets: list[tuple[str, int]], number: int) -> int:
    return sum(stake * (SPOTS[spot].pays + 1) for spot, stake in bets if number in SPOTS[spot].numbers)
