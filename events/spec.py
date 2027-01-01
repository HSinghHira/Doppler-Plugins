"""What an event consists of, and checking what people enter.

A spec is a dict that can be stored as JSON:
  title, text, colour, image, channel_id, mention, voice_id, place,
  length, places, waitlist, closes, reminders, roles, repeat
Lengths are in minutes: how long it lasts, and how long before the start sign-ups close and
reminders are sent. `repeat` is in days. When it starts is not part of it.
"""

import re

from .errors import EventError
from .when import DAY, REPEATS

MENTIONS = ("none", "everyone", "here")
MAX_TITLE, MAX_TEXT, MAX_PLACE, MAX_ADDRESS, MAX_ROLES, MAX_REMINDERS = 200, 1500, 200, 500, 10, 5
MAX_PLACES = 1000
SHORTEST, LONGEST = 5, 14 * 1440
LIMITS = {"title": MAX_TITLE, "text": MAX_TEXT, "place": MAX_PLACE, "address": MAX_ADDRESS, "roles": MAX_ROLES,
          "reminders": MAX_REMINDERS, "places": MAX_PLACES, "length": LONGEST, "closes": LONGEST}


def _text(values: dict, key: str, label: str, most: int, *, line: bool = True) -> str:
    value = values.get(key, "")
    if not isinstance(value, str):
        raise EventError(f"{label} must be text.")
    value = " ".join(value.split()) if line else value.replace("\r\n", "\n").strip()
    if len(value) > most:
        raise EventError(f"{label} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise EventError(f"{label} contains characters that cannot be saved.") from None
    return value


def _number(values: dict, key: str, label: str, default: int, least: int, most: int) -> int:
    value = values.get(key, default)
    # bool is a kind of int in Python.
    if type(value) is not int or not least <= value <= most:
        raise EventError(f"{label} must be a whole number from {least} to {most}.")
    return value


def _is_id(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"\d{1,19}", value, re.ASCII) is not None


def _list(values: dict, key: str, allowed, most: int, explanation: str) -> list:
    found = values.get(key, [])
    if not isinstance(found, list) or not all(allowed(value) for value in found):
        raise EventError(explanation)
    found = list(dict.fromkeys(found))
    if len(found) > most:
        raise EventError(f"Choose at most {most} {key}.")
    return found


def check(values) -> dict:
    """A complete spec, or an explanation of what is wrong. Channels and roles are left to the service."""
    if not isinstance(values, dict):
        raise EventError("'event' must be a JSON object.")
    spec = {
        "title": _text(values, "title", "The title", MAX_TITLE),
        "text": _text(values, "text", "The description", MAX_TEXT, line=False),
        "place": _text(values, "place", "The place", MAX_PLACE),
        "image": _text(values, "image", "The picture", MAX_ADDRESS),
    }
    if not spec["title"]:
        raise EventError("Enter a title first.")
    # Discord fetches the picture, not the bot.
    if spec["image"] and not re.fullmatch(r"https://[^\s/]+\.[^\s/]+(/\S*)?", spec["image"]):
        raise EventError("The picture must be an address that starts with https://.")
    colour = values.get("colour", "#5865f2")
    if not isinstance(colour, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", colour):
        raise EventError("The colour must look like #5865F2.")
    channel_id, mention, voice_id = values.get("channel_id"), values.get("mention", "none"), values.get("voice_id", "")
    if not _is_id(channel_id):
        raise EventError("Choose a channel.")
    if not _is_id(mention) and mention not in MENTIONS:
        raise EventError("That role does not exist.")
    if voice_id != "" and not _is_id(voice_id):
        raise EventError("That voice channel does not exist.")
    waitlist, repeat = values.get("waitlist", True), values.get("repeat", 0)
    if type(waitlist) is not bool:
        raise EventError("'waitlist' must be true or false.")
    if type(repeat) is not int or repeat and repeat not in REPEATS:
        raise EventError("An event can repeat every 1, 7, 14 or 28 days.")
    reminders = _list(values, "reminders", lambda value: type(value) is int and 0 <= value <= LONGEST, MAX_REMINDERS,
                      f"Reminders must be whole numbers of minutes from 0 to {LONGEST}.")
    spec |= {
        "colour": colour.lower(), "channel_id": channel_id, "mention": mention, "voice_id": voice_id,
        "length": _number(values, "length", "The length in minutes", 120, SHORTEST, LONGEST),
        "places": _number(values, "places", "The number of places", 0, 0, MAX_PLACES),
        "waitlist": waitlist, "repeat": repeat, "reminders": sorted(reminders, reverse=True),
        "closes": _number(values, "closes", "The minutes before the start", 0, 0, LONGEST),
        "roles": _list(values, "roles", _is_id, MAX_ROLES, "'roles' must be a list of role IDs."),
    }
    # The next one is posted when this one is over, and members need time to sign up for it.
    if repeat and spec["length"] + spec["closes"] >= repeat * 1440:
        raise EventError("It lasts too long, or sign-ups close too early, to repeat that often.")
    return spec


def check_start(starts_at, spec: dict, now: float) -> int:
    if type(starts_at) is not int:
        raise EventError("Choose when it starts.")
    if starts_at < now + 55:   # The time it takes to press Save.
        raise EventError("The start must be at least a minute from now.")
    if starts_at > now + 366 * DAY:
        raise EventError("The start can be a year from now at most.")
    if starts_at - spec["closes"] * 60 <= now:
        raise EventError("Sign-ups would already be closed. Let them close later, or start the event later.")
    return starts_at
