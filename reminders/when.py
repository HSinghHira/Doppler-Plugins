"""Moments as people write them, and when a reminder repeats. Knows nothing about Discord or the database."""

import calendar
import re
from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from .errors import ReminderError

MORNING = (9, 0)         # For a day without a time.
MOST_YEARS = 5
REPEATS = {"": "Only once", "day": "Every day", "workday": "Monday to Friday", "week": "Every week",
           "fortnight": "Every 2 weeks", "month": "Every month", "year": "Every year"}
EXAMPLES = "Try `20m`, `in 2 hours`, `tomorrow 9:00`, `friday 18:00` or `24 dec 10:00`."

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = tuple(name.casefold() for name in calendar.month_name)
WORDS = {"morning": (9, 0), "noon": (12, 0), "midday": (12, 0), "afternoon": (15, 0), "evening": (18, 0),
         "tonight": (20, 0), "midnight": (0, 0)}
UNITS = {
    "minutes": ("m", "min", "mins", "minute", "minutes"), "hours": ("h", "hr", "hrs", "hour", "hours"),
    "days": ("d", "day", "days"), "weeks": ("w", "wk", "wks", "week", "weeks"),
    "months": ("mo", "month", "months"), "years": ("y", "yr", "yrs", "year", "years"),
}
UNIT = {word: unit for unit, words in UNITS.items() for word in words}
_PART = re.compile(r"(\d{1,6}(?:\.\d{1,2})?|an?|half an?|one) *([a-z]+)(?: +and +| +|(?=\d)|$)", re.ASCII)
_CLOCK = re.compile(
    r"(?<![\d.:-])(?:at +)?(\d{1,2}):(\d{2}) *([ap]m)?(?![\d:a-z])"
    r"|(?<![\d.:-])(?:at +)?(\d{1,2}) *([ap]m)(?![a-z])"
    r"|(?<![a-z])at +(\d{1,2})(?![\d.:a-z])"
    rf"|(?<![a-z])(?:(?:at|in +the|this) +)?({'|'.join(WORDS)})(?![a-z])", re.ASCII)


def zone(name: str) -> tzinfo | None:
    if name.strip().upper() in ("", "UTC"):
        return UTC
    try:
        return ZoneInfo(name.strip())
    except (ValueError, OSError, LookupError):   # Also odd names, such as a folder's.
        return None


def _later(day: date, months: int) -> date:
    """The same day so many months later, or the last one of a shorter month."""
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def _length(text: str) -> tuple[int, int, int] | None:
    """Seconds, days and months of "1h 30m" or "2 weeks". Days are not always 24 hours long."""
    seconds, days, months = 0.0, 0.0, 0.0
    while text:
        found = _PART.match(text)
        if found is None or (unit := UNIT.get(found[2])) is None:
            return None
        amount = 0.5 if found[1].startswith("half") else 1 if found[1][0] in "ao" else float(found[1])
        if unit in ("minutes", "hours"):
            seconds += amount * (60 if unit == "minutes" else 3600)
        elif unit in ("days", "weeks"):
            days += amount * (1 if unit == "days" else 7)
        elif amount != int(amount):
            raise ReminderError("Write whole months and years.")
        else:
            months += amount * (1 if unit == "months" else 12)
        text = text[found.end():]
    whole = int(days)
    return round(seconds + (days - whole) * 86400), whole, int(months)


def _clock(found: re.Match) -> tuple[int, int]:
    if found[7]:
        return WORDS[found[7]]
    hour, minute, half = int(found[1] or found[4] or found[6]), int(found[2] or 0), found[3] or found[5]
    if half and 1 <= hour <= 12:
        hour = hour % 12 + (12 if half == "pm" else 0)
    elif half:
        raise ReminderError("With am or pm, the hour goes from 1 to 12.")
    if hour > 23 or minute > 59:
        raise ReminderError("There is no such time of day.")
    return hour, minute


def _month(word: str) -> int | None:
    return next((number for number, name in enumerate(MONTHS) if len(word) >= 3 and name.startswith(word)), None)


def _date(text: str, today: date) -> tuple[date, bool] | None:
    """A written date, and whether the year was left out."""
    if re.search(r"\d/\d", text):
        raise ReminderError("Dates with slashes mean different days in different countries. Write `24 dec` or "
                            "`2027-12-24` instead.")
    if found := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text, re.ASCII):
        year, month, day = map(int, found.groups())
    elif found := re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})?", text, re.ASCII):
        day, month, year = int(found[1]), int(found[2]), int(found[3] or 0)
    elif found := re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th|\.)? (?:of )?([a-z]+)\.?(?: (\d{4}))?", text, re.ASCII):
        day, month, year = int(found[1]), _month(found[2]), int(found[3] or 0)
    elif found := re.fullmatch(r"([a-z]+)\.? (\d{1,2})(?:st|nd|rd|th)?(?: (\d{4}))?", text, re.ASCII):
        day, month, year = int(found[2]), _month(found[1]), int(found[3] or 0)
    else:
        return None
    if month is None:
        return None
    # Without a year, 29 February means the next one there is.
    for candidate in [year] if year else range(today.year, today.year + 9):
        try:
            return date(candidate, month, day), not year
        except ValueError:
            continue
    raise ReminderError("That date does not exist.")


def _moment(day: date, clock: tuple[int, int], where: tzinfo) -> int:
    return int(datetime(day.year, day.month, day.day, *clock, tzinfo=where).timestamp())


def _parse(text: str, where: tzinfo, now: float) -> tuple[int, bool]:
    text = " ".join(text.casefold().replace(",", " ").split())
    text = re.sub(r"^(\d{4}-\d{1,2}-\d{1,2})t(?=\d)", r"\1 ", text)
    local = datetime.fromtimestamp(now, where)
    today = local.date()
    clock, rest = None, text
    if found := _CLOCK.search(text):
        clock = _clock(found)
        rest = " ".join((text[:found.start()] + " " + text[found.end():]).split())
    rest = rest.removeprefix("on ").removesuffix(" at").removesuffix(" on")

    if rest and (length := _length(rest.removeprefix("in ").removeprefix("the next "))) is not None:
        seconds, days, months = length
        if not any(length):
            raise ReminderError("That is right now. Choose a later time.")
        if clock and seconds:
            raise ReminderError(f"Use either a length of time or a time of day. {EXAMPLES}")
        day = _later(today, months) + timedelta(days=days)
        if clock:
            return _moment(day, clock, where), True
        moment = datetime.combine(day, local.time(), tzinfo=where).timestamp() if day != today else now
        return int(moment + seconds), False

    again = 0        # How many days later it is meant when the time has passed today.
    if rest in ("", "today"):
        if clock is None:
            raise ReminderError(f"When should I remind you? {EXAMPLES}" if not rest else
                                "At what time today? Write it as `today 18:00`.")
        day, again = today, 1 if not rest else 0
    elif rest in ("tomorrow", "tmrw", "tmr"):
        day = today + timedelta(days=1)
    elif rest in ("day after tomorrow", "the day after tomorrow"):
        day = today + timedelta(days=2)
    elif rest == "next week":
        day = today + timedelta(days=7)
    elif rest == "next month":
        day = _later(today, 1)
    elif rest == "next year":
        day = _later(today, 12)
    elif (word := rest.removeprefix("next ").removeprefix("this ")) and len(word) >= 3 and (
            index := next((i for i, name in enumerate(DAYS) if name.startswith(word)), None)) is not None:
        day = today + timedelta(days=(index - today.weekday()) % 7)
        if rest.startswith("next ") and day == today:
            day += timedelta(days=7)
        again = 7
    elif written := _date(rest, today):
        day, yearly = written
        if yearly and _moment(day, clock or MORNING, where) <= now:
            day, _ = _date(rest, _later(day, 12).replace(day=1))
    else:
        raise ReminderError(f"I do not understand that time. {EXAMPLES}")
    moment = _moment(day, clock or MORNING, where)
    if moment <= now and again:
        moment = _moment(day + timedelta(days=again), clock or MORNING, where)
    return moment, True


def parse(text: str, where: tzinfo, now: float) -> tuple[int, bool]:
    """The moment that is meant, and whether it depends on the time zone."""
    if len(text) > 100:
        raise ReminderError(f"I do not understand that time. {EXAMPLES}")
    try:
        moment, clock = _parse(text, where, now)
        latest = _moment(_later(datetime.fromtimestamp(now, where).date(), 12 * MOST_YEARS), (23, 59), where)
    except (OverflowError, ValueError, OSError):   # Beyond the calendar.
        moment, latest, clock = 1, 0, True
    if moment > latest:
        raise ReminderError(f"Choose a time within the next {MOST_YEARS} years.")
    if moment <= now:
        raise ReminderError("That time has already passed. Choose a later one.")
    return moment, clock


def following(first: int, repeat: str, where: tzinfo, after: float) -> int | None:
    """The first moment after `after`, counted from the first one. The time on the clock stays the same."""
    start = datetime.fromtimestamp(first, where).replace(tzinfo=None)
    near = datetime.fromtimestamp(after, where).date()

    def moment(day: date) -> int:
        return int(datetime.combine(day, start.time(), tzinfo=where).timestamp())

    days = {"day": 1, "workday": 1, "week": 7, "fortnight": 14}.get(repeat)
    months = {"month": 1, "year": 12}.get(repeat)
    if days is None and months is None:
        return None
    if days:
        step = max((near - start.date()).days // days - 1, 0)
    else:
        step = max(((near.year - start.year) * 12 + near.month - start.month) // months - 1, 0)
    while True:
        # From the first day each time, so that the 31st comes back after a shorter month.
        day = start.date() + timedelta(days=step * days) if days else _later(start.date(), step * months)
        if not (repeat == "workday" and day.weekday() > 4) and moment(day) >= first and (found := moment(day)) > after:
            return found
        step += 1


def spoken(moment: int, where: tzinfo) -> str:
    """Such as 'Fri 1 Jan 2027, 18:00', for places where Discord cannot show the reader's own time."""
    local = datetime.fromtimestamp(moment, where)
    return f"{DAYS[local.weekday()][:3].title()} {local.day} {MONTHS[local.month][:3].title()} {local:%Y, %H:%M}"
