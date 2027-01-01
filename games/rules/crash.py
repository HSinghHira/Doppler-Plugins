"""Crash: the multiplier grows until the rocket explodes, at a moment nobody knows."""

import math

GROWTH = 0.1            # After 7 seconds a bet has doubled, after 46 it is worth a hundred times as much.
HIGHEST = 100_00
TARGETS = (150, 200, 300, 500, 1000, 2500)


def crash_point(rng, edge: int) -> int:
    """`edge` is the share the house keeps, in percent. Whatever moment is chosen, it stays the same.

    The chance to get past a multiplier m is (100 - edge) / m percent.
    """
    drawn = 1 - rng.random()    # Above 0, and up to 1.
    return max(100, min(HIGHEST, int((100 - edge) / drawn)))


def multiplier(seconds: float) -> int:
    return min(HIGHEST, int(100 * math.exp(GROWTH * max(0.0, seconds)) + 1e-9))


def moment(multiplier: int) -> float:
    """After how many seconds a multiplier is reached."""
    return math.log(multiplier / 100) / GROWTH


def survives(reached: int, point: int) -> bool:
    """Whether the rocket got past this multiplier. At the very top, everybody is saved."""
    return reached < point or reached >= HIGHEST
