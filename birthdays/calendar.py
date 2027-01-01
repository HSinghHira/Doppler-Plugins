"""Dates: which days exist, when a birthday comes next, and how old somebody turns."""

from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from .errors import BirthdayError

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
MIN_AGE, MAX_AGE = 13, 120   # Discord does not allow younger members.
# Nobody is celebrated twice within this many days, so that changing the date
# over and over earns neither a message nor the role.
BETWEEN = 300


def zone(name: str) -> tzinfo | None:
    if name.strip().upper() in ("", "UTC"):
        return UTC
    try:
        return ZoneInfo(name.strip())
    except (ValueError, OSError, LookupError):   # Also odd names, such as a folder's.
        return None


def written(day: int, month: int, year: int | None = None) -> str:
    return f"{day} {MONTHS[month - 1]}" + (f" {year}" if year else "")


def check(day, month, year, today: date):
    """Refuse a birthday that cannot be one."""
    for value in (day, month) if year is None else (day, month, year):
        if type(value) is not int:   # bool is a kind of int in Python.
            raise BirthdayError("Day, month and year must be whole numbers.")
    try:
        # Without a year, 29 February is fine.
        born = date(2000 if year is None else year, month, day)
    except (ValueError, OverflowError):
        raise BirthdayError("That date does not exist.") from None
    if year is not None:
        age = today.year - year - ((today.month, today.day) < (born.month, born.day))
        if not MIN_AGE <= age <= MAX_AGE:
            raise BirthdayError("That year cannot be right. Check it, or leave it out.")


def in_year(day: int, month: int, year: int, leap: str) -> date:
    """The birthday in that year. `leap` says what becomes of 29 February in the other years."""
    try:
        return date(year, month, day)
    except ValueError:
        return date(year, 2, 28) if leap == "before" else date(year, 3, 1)


def next_day(day: int, month: int, today: date, leap: str, celebrated: date | None = None) -> date:
    """The next celebration, which is today for the whole of today."""
    for year in range(today.year, today.year + 3):
        found = in_year(day, month, year, leap)
        if found >= today and (celebrated in (None, found) or abs((found - celebrated).days) >= BETWEEN):
            return found
    raise AssertionError("There is a birthday every year.")


def moment(day: date, hour: int, where: tzinfo) -> float:
    return datetime(day.year, day.month, day.day, hour, tzinfo=where).timestamp()


def local_day(now: float, where: tzinfo) -> date:
    return datetime.fromtimestamp(now, where).date()


def days_later(day: date, days: int) -> date:
    return day + timedelta(days=days)
