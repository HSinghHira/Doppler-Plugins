"""What a giveaway consists of, and checking what people enter.

A spec is a dict that can be stored as JSON:
  prize, text, colour, image, channel_id, mention, winners,
  roles, roles_mode, blocked, level, invites, member_days, account_days
"""

import re

from .errors import GiveawayError

MENTIONS = ("none", "everyone", "here")
MODES = ("any", "all")
MAX_PRIZE, MAX_TEXT, MAX_ADDRESS, MAX_ROLES = 200, 1500, 500, 10
MAX_WINNERS = 20
SHORTEST, LONGEST = 60, 366 * 86400
# Requirements with a number, where 0 means that there is none.
NUMBERS = {"level": ("The level", 500), "invites": ("The number of invites", 100_000),
           "member_days": ("The days on the server", 3650), "account_days": ("The age of the account", 3650)}
LIMITS = {"prize": MAX_PRIZE, "text": MAX_TEXT, "address": MAX_ADDRESS, "roles": MAX_ROLES, "winners": MAX_WINNERS,
          **{key: most for key, (_, most) in NUMBERS.items()}}


def _text(values: dict, key: str, label: str, most: int, *, line: bool = True) -> str:
    value = values.get(key, "")
    if not isinstance(value, str):
        raise GiveawayError(f"{label} must be text.")
    value = " ".join(value.split()) if line else value.replace("\r\n", "\n").strip()
    if len(value) > most:
        raise GiveawayError(f"{label} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise GiveawayError(f"{label} contains characters that cannot be saved.") from None
    return value


def _number(values: dict, key: str, label: str, least: int, most: int) -> int:
    value = values.get(key, least)
    # bool is a kind of int in Python.
    if type(value) is not int or not least <= value <= most:
        raise GiveawayError(f"{label} must be a whole number from {least} to {most}.")
    return value


def _is_id(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"\d{1,19}", value, re.ASCII) is not None


def _roles(values: dict, key: str) -> list[str]:
    roles = values.get(key, [])
    if not isinstance(roles, list) or not all(_is_id(role) for role in roles):
        raise GiveawayError(f"'{key}' must be a list of role IDs.")
    roles = list(dict.fromkeys(roles))
    if len(roles) > MAX_ROLES:
        raise GiveawayError(f"Choose at most {MAX_ROLES} roles.")
    return roles


def check(values) -> dict:
    """A complete spec, or an explanation of what is wrong. Channels and roles are left to the service."""
    if not isinstance(values, dict):
        raise GiveawayError("'giveaway' must be a JSON object.")
    spec = {
        "prize": _text(values, "prize", "The prize", MAX_PRIZE),
        "text": _text(values, "text", "The description", MAX_TEXT, line=False),
        "image": _text(values, "image", "The picture", MAX_ADDRESS),
    }
    if not spec["prize"]:
        raise GiveawayError("Enter a prize first.")
    # Discord fetches the picture, not the bot.
    if spec["image"] and not re.fullmatch(r"https://[^\s/]+\.[^\s/]+(/\S*)?", spec["image"]):
        raise GiveawayError("The picture must be an address that starts with https://.")
    colour = values.get("colour", "#5865f2")
    if not isinstance(colour, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", colour):
        raise GiveawayError("The colour must look like #5865F2.")
    channel_id, mention = values.get("channel_id"), values.get("mention", "none")
    if not _is_id(channel_id):
        raise GiveawayError("Choose a channel.")
    if not _is_id(mention) and mention not in MENTIONS:
        raise GiveawayError("That role does not exist.")
    mode = values.get("roles_mode", "any")
    if mode not in MODES:
        raise GiveawayError("'roles_mode' must be any or all.")
    spec |= {
        "colour": colour.lower(), "channel_id": channel_id, "mention": mention,
        "winners": _number(values, "winners", "The number of winners", 1, MAX_WINNERS),
        "roles": _roles(values, "roles"), "roles_mode": mode, "blocked": _roles(values, "blocked"),
        **{key: _number(values, key, label, 0, most) for key, (label, most) in NUMBERS.items()},
    }
    if set(spec["roles"]) & set(spec["blocked"]):
        raise GiveawayError("The same role cannot be both needed and excluded.")
    return spec


def check_end(ends_at, now: float) -> int:
    if type(ends_at) is not int:
        raise GiveawayError("Choose when it ends.")
    if ends_at < now + SHORTEST - 5:   # The time it takes to press Save.
        raise GiveawayError("The end must be at least a minute from now.")
    if ends_at > now + LONGEST:
        raise GiveawayError("A giveaway can run for a year at most.")
    return ends_at
