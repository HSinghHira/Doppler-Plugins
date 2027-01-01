"""Days, hours and periods in the operator's time zone. Knows nothing about Discord."""

from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
# Whole weeks, so that two periods always have the same days of the week.
PERIODS = {7: "7 days", 28: "4 weeks", 91: "13 weeks", 364: "52 weeks"}
REPORTS = ("weekly", "monthly")


def zone(name: str) -> tzinfo | None:
    if name.strip().upper() in ("", "UTC"):
        return UTC
    try:
        return ZoneInfo(name.strip())
    except (ValueError, OSError, LookupError):  # Also odd names, such as a folder's.
        return None


def iso(day: int) -> str:
    return date.fromordinal(day).isoformat()


def bucket_size(days: int) -> int:
    """How many days one bar of a chart stands for."""
    return 1 if days <= 31 else 7


def report_due(mode: str, hour: int, now: datetime) -> date:
    """The day of the newest report that should be out by now. `now` is local time."""
    day = now.date()
    day = day - timedelta(days=day.weekday()) if mode == "weekly" else day.replace(day=1)
    if datetime.combine(day, time(hour)) > now.replace(tzinfo=None):
        day = day - timedelta(days=7) if mode == "weekly" else (day - timedelta(days=1)).replace(day=1)
    return day


def report_period(mode: str, due: date) -> tuple[int, int]:
    """The first and last day that the report of `due` is about: the week or month before."""
    last = due - timedelta(days=1)
    first = due - timedelta(days=7) if mode == "weekly" else last.replace(day=1)
    return first.toordinal(), last.toordinal()
