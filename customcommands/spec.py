"""What a command of the server's own consists of, and checking what people enter.

A spec is a dict that can be stored as JSON:
  name, description, style, text, title, colour, image, who, role_id, private
"""

import re

from discord.app_commands.commands import validate_name

from .errors import CommandError

STYLES = ("text", "card")
AUDIENCES = ("everyone", "role", "staff")
MAX_NAME, MAX_DESCRIPTION, MAX_TITLE, MAX_ADDRESS = 32, 100, 256, 500
# A little less than Discord takes, which leaves room for what is filled in.
MAX_TEXT = {"text": 1800, "card": 3500}
MAX_INPUT = 200
DEFAULT_COLOUR = "#5865f2"

# Commands of Doppler, its official plugins and the other plugins in this repository. Discord allows
# each name once, and a plugin whose command is taken does not start. So these stay free, even for
# plugins that are not installed yet.
RESERVED = frozenset("""
    bot-info embed kick ban unban mute unmute warn history purge slowmode user-info role-info server-info play
    ticket ticket-panel verify-panel verify-member autorole automod welcome role-panel serverlog alerts rank levels
    give-xp remove-xp level-reward fancy-channel server-stats free-games free-games-post rules rule counting
    counting-admin invites invite-leaderboard invite-admin invite-reward voice voice-admin birthday birthday-admin
    schedule starboard starboard-admin custom-command sticky sticky-message giveaway issue issue-panel
    suggest suggestion suggestion-panel
    balance daily pay richest shop economy-admin buy work crime activity rob collect bank inventory item
    apply application application-admin
    event events
    remind reminders
    poll polls
    qotd qotd-admin
    quests
    weather
    tag tags faq autoresponder
    guard
    backup
    embed-builder
    auto-react
    stats stats-admin
    game games
""".split())


def _text(values: dict, key: str, label: str, most: int, *, line: bool = True) -> str:
    value = values.get(key, "")
    if not isinstance(value, str):
        raise CommandError(f"{label} must be text.")
    value = " ".join(value.split()) if line else value.replace("\r\n", "\n").strip()
    if len(value) > most:
        raise CommandError(f"{label} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise CommandError(f"{label} contains characters that cannot be saved.") from None
    return value


def check_name(value) -> str:
    """The name as Discord wants it. "/Server Info" becomes "server-info"."""
    if not isinstance(value, str) or not value.strip().lstrip("/").strip():
        raise CommandError("Give the command a name.")
    name = "-".join(value.strip().lstrip("/").lower().split())
    try:
        name.encode()
        return validate_name(name)
    except ValueError:
        raise CommandError(
            "The name can have up to 32 letters, numbers, hyphens and underscores, such as server-ip."
        ) from None


def _choice(value, choices, label: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise CommandError(f"{label} has no such choice.")
    return value


def answers(text: str) -> list[str]:
    """The bot picks one of these. A line with nothing but --- separates them."""
    return [part.strip() for part in re.split(r"(?m)^[ \t]*---[ \t]*$", text) if part.strip()]


def check(values) -> dict:
    """A complete spec, or an explanation of what is wrong. Whether names and roles exist is left to the service."""
    if not isinstance(values, dict):
        raise CommandError("'command' must be a JSON object.")
    style = _choice(values.get("style", "text"), STYLES, "The look")
    spec = {
        "name": check_name(values.get("name")),
        "description": _text(values, "description", "The description", MAX_DESCRIPTION),
        "style": style, "text": _text(values, "text", "The answer", MAX_TEXT[style], line=False),
        "title": "", "colour": DEFAULT_COLOUR, "image": "",
        "who": _choice(values.get("who", "everyone"), AUDIENCES, "Who can use it"), "role_id": "0",
        "private": values.get("private", False),
    }
    if not isinstance(spec["private"], bool):
        raise CommandError("'private' must be true or false.")
    if spec["who"] == "role":
        role_id = values.get("role_id")
        if not isinstance(role_id, str) or not re.fullmatch(r"[1-9]\d{0,18}", role_id, re.ASCII):
            raise CommandError("Choose the role that can use it.")
        spec["role_id"] = role_id
    if style == "card":
        spec["title"] = _text(values, "title", "The title", MAX_TITLE)
        spec["image"] = _text(values, "image", "The picture", MAX_ADDRESS)
        # Discord fetches the picture, not the bot.
        if spec["image"] and not re.fullmatch(r"https://[^\s/]+\.[^\s/]+(/\S*)?", spec["image"]):
            raise CommandError("The picture must be an address that starts with https://.")
        colour = values.get("colour", DEFAULT_COLOUR)
        if not isinstance(colour, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", colour):
            raise CommandError("The colour must look like #5865F2.")
        spec["colour"] = colour.lower()
    if not (answers(spec["text"]) or spec["title"] or spec["image"]):
        raise CommandError("Write an answer first.")
    return spec


def asks_for(spec: dict) -> tuple[bool, bool]:
    """Whether the command needs a member and a text from whoever uses it."""
    everything = f"{spec['title']}\n{spec['text']}"
    return "{member}" in everything, "{input}" in everything


def shape(spec: dict) -> tuple:
    """What Discord knows about the command. It only has to be told again when this changes."""
    return spec["name"], describe(spec), spec["who"] == "staff", *asks_for(spec)


def describe(spec: dict) -> str:
    return spec["description"] or "A command of this server"
