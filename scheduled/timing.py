"""When a message is due. Knows nothing about Discord or the database."""

import calendar
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

ONCE = "once"
REPEATS = (ONCE, "minutes", "hours", "days", "weeks", "months", "years")
MONTHLY = ("day", "last", "weekday")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_ORDINALS = ("first", "second", "third", "fourth", "last")


def zone(name: str) -> tzinfo | None:
    if name.strip().upper() in ("", "UTC"):
        return UTC
    try:
        return ZoneInfo(name.strip())
    except (ValueError, OSError, LookupError):   # Also odd names, such as a folder's.
        return None


@dataclass(frozen=True)
class Plan:
    """Dates and times are those on a clock in the chosen time zone."""

    start: date                       # The first day it may be posted.
    hour: int
    minute: int
    repeat: str = ONCE
    every: int = 1                    # Every so many minutes, days, weeks, ...
    weekdays: tuple[int, ...] = ()    # Only for weeks. Monday is 0.
    monthly: str = "day"              # The same day, the last day, or the same weekday, such as the second Friday.
    until: date | None = None         # The last day it may be posted.


def _in_month(year: int, month: int, day: int) -> date:
    """That day, or the last one in months that are shorter."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _nth_weekday(year: int, month: int, like: date) -> date:
    """The same weekday of the month as `like`. A fifth one counts as the last."""
    first = date(year, month, 1)
    day = 1 + (like.weekday() - first.weekday()) % 7 + 7 * ((like.day - 1) // 7)
    return date(year, month, day if day <= calendar.monthrange(year, month)[1] else day - 7)


def _days(plan: Plan, near: date):
    """The days on which it is posted, in order, beginning a little before `near` or with the first one."""
    start, every = plan.start, plan.every
    if plan.repeat == ONCE:
        yield start
    elif plan.repeat == "days":
        step = max((near - start).days // every - 1, 0)
        while True:
            yield start + timedelta(days=step * every)
            step += 1
    elif plan.repeat == "weeks":
        monday = start - timedelta(days=start.weekday())
        step = max((near - monday).days // (7 * every) - 1, 0)
        while True:
            for weekday in sorted(plan.weekdays) or (start.weekday(),):
                day = monday + timedelta(days=step * every * 7 + weekday)
                if day >= start:
                    yield day
            step += 1
    else:
        months = every * (12 if plan.repeat == "years" else 1)
        first = start.year * 12 + start.month - 1
        step = max((near.year * 12 + near.month - 1 - first) // months - 1, 0)
        while True:
            year, month = divmod(first + step * months, 12)
            if plan.repeat == "years" or plan.monthly == "day":
                yield _in_month(year, month + 1, start.day)
            elif plan.monthly == "last":
                yield _in_month(year, month + 1, 31)
            else:
                yield _nth_weekday(year, month + 1, start)
            step += 1


def following(plan: Plan, where: tzinfo, after: float) -> int | None:
    """The first moment after `after` at which the message is due, or None when there is none."""
    def moment(day: date) -> float:
        # Through the date, because days on which the clocks change are not 24 hours long.
        return datetime(day.year, day.month, day.day, plan.hour, plan.minute, tzinfo=where).timestamp()

    if plan.repeat in ("minutes", "hours"):
        step = plan.every * (60 if plan.repeat == "minutes" else 3600)
        first = moment(plan.start)
        found = first if first > after else first + step * (math.floor((after - first) / step) + 1)
        over = plan.until and datetime.fromtimestamp(found, where).date() > plan.until
        return None if over else int(found)
    try:
        for day in _days(plan, datetime.fromtimestamp(after, where).date()):
            if plan.until and day > plan.until:
                return None
            if (found := moment(day)) > after:
                return int(found)
    except (OverflowError, ValueError):
        pass   # Python's calendar ends with the year 9999.
    return None


def coming(plan: Plan, where: tzinfo, after: float, count: int) -> list[int]:
    found = []
    while len(found) < count and (moment := following(plan, where, after)) is not None:
        found.append(moment)
        after = moment
    return found


def describe(plan: Plan) -> str:
    """Such as 'Every 2 weeks on Monday and Friday at 18:00'."""
    clock, every, start = f"{plan.hour:02}:{plan.minute:02}", plan.every, plan.start
    if plan.repeat == ONCE:
        return f"Once, on {long_date(start)} at {clock}"
    unit = plan.repeat.removesuffix("s")
    text = f"Every {unit}" if every == 1 else f"Every {every} {plan.repeat}"
    if plan.repeat == "weeks":
        names = [DAYS[day] for day in sorted(plan.weekdays) or (start.weekday(),)]
        if every == 1 and len(names) == 7:
            text = "Every day"
        else:
            text += " on " + (", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0])
    elif plan.repeat == "months":
        text += {
            "day": f" on day {start.day}", "last": " on the last day",
            "weekday": f" on the {_ORDINALS[(start.day - 1) // 7]} {DAYS[start.weekday()]}",
        }[plan.monthly]
    elif plan.repeat == "years":
        text += f" on {start.day} {calendar.month_name[start.month]}"
    if plan.repeat not in ("minutes", "hours"):
        text += f" at {clock}"
    return text + (f", until {long_date(plan.until)}" if plan.until else "")


def long_date(day: date) -> str:
    return f"{day.day} {calendar.month_name[day.month]} {day.year}"
