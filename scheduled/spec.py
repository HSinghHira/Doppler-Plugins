"""What a scheduled message consists of, and checking what people enter.

A spec is a dict that can be stored as JSON:
  name, channel_id, mention, style, text, title, colour, image, replace, quiet, silent, publish
  and schedule: start, time, repeat, every, weekdays, monthly, until
"""

import re
from datetime import date

from .errors import ScheduleError
from .timing import MONTHLY, ONCE, REPEATS, Plan

STYLES = ("text", "card")
MENTIONS = ("none", "everyone", "here")
MAX_NAME, MAX_TITLE, MAX_ADDRESS = 80, 256, 500
# A little less than Discord takes, which leaves room for the mention and for what is filled in.
MAX_TEXT = {"text": 1900, "card": 4000}
MOST = {"minutes": 1440, "hours": 720, "days": 365, "weeks": 52, "months": 24, "years": 10}
LEAST_MINUTES = 5
FIRST_YEAR, LAST_YEAR = 2020, 2100
FLAGS = {"replace": False, "quiet": False, "silent": False, "publish": False}


def _text(values: dict, key: str, label: str, most: int, *, line: bool = True) -> str:
    value = values.get(key, "")
    if not isinstance(value, str):
        raise ScheduleError(f"{label} must be text.")
    value = " ".join(value.split()) if line else value.replace("\r\n", "\n").strip()
    if len(value) > most:
        raise ScheduleError(f"{label} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ScheduleError(f"{label} contains characters that cannot be saved.") from None
    return value


def _choice(value, choices, label: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ScheduleError(f"{label} has no such choice.")
    return value


def _date(value, label: str) -> date:
    try:
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value, re.ASCII):
            raise ValueError
        day = date.fromisoformat(value)
    except ValueError:
        raise ScheduleError(f"{label} must be a date such as 2027-12-31.") from None
    if not FIRST_YEAR <= day.year <= LAST_YEAR:
        raise ScheduleError(f"{label} must be between {FIRST_YEAR} and {LAST_YEAR}.")
    return day


def check_schedule(values) -> dict:
    if not isinstance(values, dict):
        raise ScheduleError("'schedule' must be a JSON object.")
    start = _date(values.get("start"), "The date")
    clock = values.get("time")
    if not isinstance(clock, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", clock, re.ASCII):
        raise ScheduleError("The time must look like 18:00.")
    repeat = _choice(values.get("repeat", ONCE), REPEATS, "Repeat")
    schedule = {"start": start.isoformat(), "time": clock, "repeat": repeat, "every": 1, "weekdays": [],
                "monthly": "day", "until": ""}
    if repeat == ONCE:
        return schedule
    every, least = values.get("every", 1), LEAST_MINUTES if repeat == "minutes" else 1
    # bool is a kind of int in Python.
    if type(every) is not int or not least <= every <= MOST[repeat]:
        raise ScheduleError(f"With {repeat}, the number must be from {least} to {MOST[repeat]}.")
    schedule["every"] = every
    if repeat == "weeks":
        weekdays = values.get("weekdays", [])
        if not isinstance(weekdays, list) or any(type(day) is not int or not 0 <= day <= 6 for day in weekdays):
            raise ScheduleError("The weekdays must be numbers from 0 to 6.")
        schedule["weekdays"] = sorted(set(weekdays)) or [start.weekday()]
    if repeat == "months":
        schedule["monthly"] = _choice(values.get("monthly", "day"), MONTHLY, "The day of the month")
    if values.get("until"):
        until = _date(values["until"], "The last day")
        if until < start:
            raise ScheduleError("The last day is before the first one.")
        schedule["until"] = until.isoformat()
    return schedule


def plan_of(schedule: dict) -> Plan:
    hour, minute = map(int, schedule["time"].split(":"))
    return Plan(
        start=date.fromisoformat(schedule["start"]), hour=hour, minute=minute, repeat=schedule["repeat"],
        every=schedule["every"], weekdays=tuple(schedule["weekdays"]), monthly=schedule["monthly"],
        until=date.fromisoformat(schedule["until"]) if schedule["until"] else None,
    )


def check(values) -> dict:
    """A complete spec, or an explanation of what is wrong. Channels and roles are left to the service."""
    if not isinstance(values, dict):
        raise ScheduleError("'message' must be a JSON object.")
    channel_id, mention = values.get("channel_id"), values.get("mention", "none")
    if not isinstance(channel_id, str) or not re.fullmatch(r"\d{1,19}", channel_id, re.ASCII):
        raise ScheduleError("Choose a channel.")
    if not isinstance(mention, str) or mention not in MENTIONS and not re.fullmatch(r"\d{1,19}", mention, re.ASCII):
        raise ScheduleError("That role does not exist.")
    style = _choice(values.get("style", "text"), STYLES, "The look")
    spec = {
        "channel_id": channel_id, "mention": mention, "style": style,
        "text": _text(values, "text", "The text", MAX_TEXT[style], line=False),
        "title": "", "colour": "#5865f2", "image": "",
    }
    if style == "card":
        spec["title"] = _text(values, "title", "The title", MAX_TITLE)
        spec["image"] = _text(values, "image", "The picture", MAX_ADDRESS)
        # Discord fetches the picture, not the bot.
        if spec["image"] and not re.fullmatch(r"https://[^\s/]+\.[^\s/]+(/\S*)?", spec["image"]):
            raise ScheduleError("The picture must be an address that starts with https://.")
        colour = values.get("colour", spec["colour"])
        if not isinstance(colour, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", colour):
            raise ScheduleError("The colour must look like #5865F2.")
        spec["colour"] = colour.lower()
    if not (spec["text"] or spec["title"] or spec["image"]):
        raise ScheduleError("Write a message first.")
    for key, default in FLAGS.items():
        spec[key] = values.get(key, default)
        if not isinstance(spec[key], bool):
            raise ScheduleError(f"'{key}' must be true or false.")
    name = _text(values, "name", "The name", MAX_NAME)
    fallback = " ".join((spec["title"] or spec["text"] or "Picture").split())
    spec["name"] = name or (fallback if len(fallback) <= 40 else fallback[:39].rstrip() + "…")
    spec["schedule"] = check_schedule(values.get("schedule"))
    return spec
