"""When the next question is due. Knows nothing about Discord or the database."""

import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from .errors import QotdError

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
EVERY_DAY = ", ".join(name[:3] for name in DAYS)
MAX_TIMES = 3
MAX_EVERY = 30
_TIME = re.compile(r"(\d{1,2}):(\d{2})")


@dataclass(frozen=True)
class Plan:
    """Times are those on a clock in the chosen time zone."""

    times: tuple[tuple[int, int], ...]
    weekdays: tuple[int, ...] = ()      # Only for weeks. Monday is 0.
    days: bool = False                  # Count days instead of weeks.
    every: int = 1                      # Every so many weeks or days, counted from `start`.
    start: date = date(2024, 1, 1)


def _list(text: str) -> list[str]:
    return [part for part in re.split(r"[\s,;]+", text.strip()) if part]


def read_times(text: str) -> tuple[tuple[int, int], ...]:
    found = set()
    for part in _list(text):
        match = _TIME.fullmatch(part)
        if not match or int(match[1]) > 23 or int(match[2]) > 59:
            raise QotdError(f"“{part[:20]}” is not a time. Write times such as 9:00 or 18:30.")
        found.add((int(match[1]), int(match[2])))
    if not 1 <= len(found) <= MAX_TIMES:
        raise QotdError(f"Enter one to {MAX_TIMES} times, such as 9:00, 18:30.")
    return tuple(sorted(found))


def read_weekdays(text: str) -> tuple[int, ...]:
    short, found = [name[:3].lower() for name in DAYS], set()
    for part in _list(text):
        if (day := part[:3].lower()) not in short:
            raise QotdError(f"“{part[:20]}” is not a day of the week. Write them such as Mon, Wed, Fri.")
        found.add(short.index(day))
    if not found:
        raise QotdError("Choose at least one day of the week.")
    return tuple(sorted(found))


def read_zone(name: str) -> tzinfo:
    if name.strip().upper() in ("", "UTC"):
        return UTC
    try:
        return ZoneInfo(name.strip())
    except (ValueError, OSError, LookupError):      # Also odd names, such as a folder's.
        raise QotdError("That time zone does not exist. Use a name such as Europe/Berlin.") from None


def _falls_on(plan: Plan, day: date) -> bool:
    if plan.days:
        return day >= plan.start and (day - plan.start).days % plan.every == 0
    monday, first = (one - timedelta(days=one.weekday()) for one in (day, plan.start))
    return day >= plan.start and day.weekday() in plan.weekdays and (monday - first).days // 7 % plan.every == 0


def following(plan: Plan, where: tzinfo, after: float) -> int:
    """The first moment after `after` at which a question is due."""
    day = max(datetime.fromtimestamp(after, where).date(), plan.start)
    for step in range(7 * plan.every + 8):
        one = day + timedelta(days=step)
        if not _falls_on(plan, one):
            continue
        # Through the date, because days on which the clocks change are not 24 hours long.
        moments = sorted(datetime(one.year, one.month, one.day, hour, minute, tzinfo=where).timestamp()
                         for hour, minute in plan.times)
        for moment in moments:
            if moment > after:
                return int(moment)
    raise AssertionError("Every plan has a next time.")


def begin(plan: Plan, where: tzinfo, now: float) -> Plan:
    """The plan, counted from the first day on which it can be used."""
    every_time = replace(plan, every=1, start=datetime.fromtimestamp(now, where).date())
    return replace(plan, start=datetime.fromtimestamp(following(every_time, where, now), where).date())


def describe(plan: Plan) -> str:
    """Such as 'Every 2 weeks on Monday and Friday at 18:00'."""
    def joined(words: list[str]) -> str:
        return ", ".join(words[:-1]) + " and " + words[-1] if len(words) > 1 else words[0]

    clock = joined([f"{hour:02}:{minute:02}" for hour, minute in plan.times])
    if plan.days or plan.every == 1 and len(plan.weekdays) == 7:
        text = "Every day" if plan.every == 1 else f"Every {plan.every} days"
    else:
        text = ("Every week on " if plan.every == 1 else f"Every {plan.every} weeks on ") + joined(
            [DAYS[day] for day in plan.weekdays])
    return f"{text} at {clock}"
