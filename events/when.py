"""Dates, times and lengths, as people write them. Knows nothing about Discord or the database."""

import math
import re
from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from .errors import EventError

MINUTE, HOUR, DAY = 60, 3600, 86400
SECONDS = {"m": MINUTE, "h": HOUR, "d": DAY, "w": 7 * DAY}
LENGTH = re.compile(r"(\d{1,6}) *(m|min|mins|minutes?|h|hrs?|hours?|d|days?|w|weeks?)(?![a-z])[ ,]*")
MOMENT = re.compile(r"(?:(\d{4}-\d{2}-\d{2}|[a-z]+) +(?:at +)?)?(\d{1,2}):(\d{2})", re.ASCII)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
REPEATS = {1: "Every day", 7: "Every week", 14: "Every 2 weeks", 28: "Every 4 weeks"}


def zone(name: str) -> tzinfo | None:
    if name.strip().upper() in ("", "UTC"):
        return UTC
    try:
        return ZoneInfo(name.strip())
    except (ValueError, OSError, LookupError):   # Also odd names, such as a folder's.
        return None


def _length(text: str) -> int | None:
    rest, total = text.strip().casefold(), 0
    while rest and (found := LENGTH.match(rest)):
        total += int(found[1]) * SECONDS[found[2][0]]
        rest = rest[found.end():]
    return total if total and not rest else None


def parse_length(text: str) -> int:
    """Seconds from "90m", "2h 30m" or "1 day"."""
    if (seconds := _length(text)) is None:
        raise EventError("Write how long it lasts, such as `90m`, `2h` or `1d`.")
    return seconds


def parse_start(text: str, where: tzinfo, now: float) -> int:
    """The moment meant by "2027-01-31 20:00", "friday 20:00", "tomorrow 20:00", "20:00" or "in 3h"."""
    text = " ".join(text.casefold().split())
    if seconds := _length(text.removeprefix("in ")):
        return math.ceil((now + seconds) / MINUTE) * MINUTE
    found, today = MOMENT.fullmatch(text), datetime.fromtimestamp(now, where).date()
    try:
        if found is None:
            raise ValueError
        word, hour, minute = found[1], int(found[2]), int(found[3])
        again = 0        # How many days later it is meant when the time has passed today.
        if word is None:
            day, again = today, 1
        elif word in ("today", "tomorrow"):
            day = today + timedelta(days=word == "tomorrow")
        elif word in WEEKDAYS:
            day, again = today + timedelta(days=(WEEKDAYS.index(word) - today.weekday()) % 7), 7
        else:
            day = date.fromisoformat(word)
        moment = _at(day, hour, minute, where)
        return moment if moment > now or not again else _at(day + timedelta(days=again), hour, minute, where)
    except (ValueError, OverflowError):
        raise EventError("Write when it starts, such as `2027-01-31 20:00`, `friday 20:00`, `tomorrow 20:00` or "
                         "`in 3h`.") from None


def _at(day: date, hour: int, minute: int, where: tzinfo) -> int:
    # Through the date, because days on which the clocks change are not 24 hours long.
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=where).timestamp())


def following(starts_at: int, days: int, where: tzinfo, after: float) -> int:
    """The first repetition after `after`, at the same time on the clock."""
    first = datetime.fromtimestamp(starts_at, where)
    step = max(int((after - starts_at) // (days * DAY)), 1)
    while True:
        moment = _at(first.date() + timedelta(days=step * days), first.hour, first.minute, where)
        if moment > after:
            return moment
        step += 1


def lasting(minutes: int) -> str:
    """Such as "2 hours 30 minutes"."""
    days, rest = divmod(minutes, 1440)
    parts = ((days, "day"), (rest // 60, "hour"), (rest % 60, "minute"))
    return " ".join(f"{number} {name}{'' if number == 1 else 's'}" for number, name in parts if number)
