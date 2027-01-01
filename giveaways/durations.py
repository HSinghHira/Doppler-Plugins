"""Lengths of time, as people write them in commands."""

import re

from .errors import GiveawayError

SECONDS = {"m": 60, "h": 3600, "d": 86400, "w": 604800}
WORDS = re.compile(r"(\d{1,6}) *(m|min|mins|minutes?|h|hrs?|hours?|d|days?|w|weeks?)(?![a-z])[ ,]*")


def parse(text: str) -> int:
    """Seconds from "30m", "1d 12h" or "2 weeks"."""
    rest, total = text.strip().casefold(), 0
    while rest and (found := WORDS.match(rest)):
        total += int(found[1]) * SECONDS[found[2][0]]
        rest = rest[found.end():]
    if rest or not total:
        raise GiveawayError("Write how long it runs, such as `30m`, `12h`, `3d` or `1d 12h`.")
    return total
