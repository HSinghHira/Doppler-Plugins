"""Lengths of time, as people write and read them."""

import re

from .errors import ModerationError

UNITS = (("week", 604800), ("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1))
NAMES = {
    "s": 1, "sec": 1, "secs": 1, "m": 60, "min": 60, "mins": 60, "h": 3600, "hr": 3600, "hrs": 3600,
    "d": 86400, "w": 604800, "wk": 604800,
} | {name: seconds for name, seconds in UNITS} | {f"{name}s": seconds for name, seconds in UNITS}
PART = re.compile(r"(\d{1,8})\s*([a-z]+)[\s,]*")
LONGEST = 366 * 86400


def parse(text: str, longest: int = LONGEST) -> int:
    """Seconds from "10m", "1h 30m" or "2 days"."""
    rest, total = text.strip().casefold(), 0
    while match := PART.match(rest):
        unit = NAMES.get(match[2])
        if unit is None:
            break
        total += int(match[1]) * unit
        rest = rest[match.end():]
    if rest or not total:
        raise ModerationError("Write a length of time such as `10m`, `2h`, `7d` or `1h 30m`.")
    if total > longest:
        raise ModerationError(f"That is too long. The most is {describe(longest)}.")
    return total


def describe(seconds: int) -> str:
    """The two largest units, such as "1 day 2 hours"."""
    parts = []
    for name, size in UNITS[1:]:  # "14 days" reads better than "2 weeks" next to other limits.
        count, seconds = divmod(seconds, size)
        if count:
            parts.append(f"{count} {name}{'' if count == 1 else 's'}")
    return " ".join(parts[:2]) or "0 seconds"
