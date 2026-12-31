"""How much XP a level takes. The steps are the ones members know from MEE6."""

from bisect import bisect_right
from itertools import accumulate

MAX_LEVEL = 500
XP_PER_MESSAGE = (15, 25)
SECONDS_BETWEEN = 60


def step(level: int) -> int:
    """XP to get from this level to the next one."""
    return 5 * level * level + 50 * level + 100


# STARTS[n] is the total XP at which level n begins.
STARTS = (0, *accumulate(step(level) for level in range(MAX_LEVEL)))
MAX_XP = STARTS[-1]


def level_at(xp: int) -> int:
    return bisect_right(STARTS, xp) - 1


def progress(xp: int) -> dict:
    """The level, the XP collected since it began, and the XP it takes in total."""
    level = level_at(xp)
    return {"level": level, "into": xp - STARTS[level], "needed": step(level)}
