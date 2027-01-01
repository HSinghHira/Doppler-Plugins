"""What a sticky message consists of, checking what people enter, and turning it into Discord's send().

A spec is a dict that can be stored as JSON:
  style, text, title, colour, image: what it looks like
  after: how many new messages it takes before it moves down
  wait: the shortest time between two moves, in seconds
  bots: whether messages from other bots count
"""

import re

import discord

from .errors import StickyError

STYLES = ("text", "card")
MAX_TITLE, MAX_ADDRESS = 256, 500
# A little less than Discord takes, which leaves room for what is filled in.
MAX_TEXT = {"text": 1900, "card": 4000}
MAX_AFTER = 100
MIN_WAIT, MAX_WAIT = 5, 3600
DEFAULTS = {"style": "text", "text": "", "title": "", "colour": "#5865f2", "image": "", "after": 1, "wait": 10,
            "bots": False}
LOOK = ("style", "text", "title", "colour", "image")


def _text(values: dict, key: str, label: str, most: int, *, line: bool = True) -> str:
    value = values[key]
    if not isinstance(value, str):
        raise StickyError(f"{label} must be text.")
    value = " ".join(value.split()) if line else value.replace("\r\n", "\n").strip()
    if len(value) > most:
        raise StickyError(f"{label} can have at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise StickyError(f"{label} contains characters that cannot be saved.") from None
    return value


def _number(values: dict, key: str, label: str, least: int, most: int) -> int:
    value = values[key]
    # bool is a kind of int in Python.
    if type(value) is not int or not least <= value <= most:
        raise StickyError(f"{label} must be a whole number from {least} to {most}.")
    return value


def check(values) -> dict:
    """A complete spec, or an explanation of what is wrong."""
    if not isinstance(values, dict):
        raise StickyError("'sticky' must be a JSON object.")
    values = DEFAULTS | values
    style = values["style"]
    if not isinstance(style, str) or style not in STYLES:
        raise StickyError("The look has no such choice.")
    spec = DEFAULTS | {"style": style, "text": _text(values, "text", "The text", MAX_TEXT[style], line=False)}
    if style == "card":
        spec["title"] = _text(values, "title", "The title", MAX_TITLE)
        spec["image"] = _text(values, "image", "The picture", MAX_ADDRESS)
        # Discord fetches the picture, not the bot.
        if spec["image"] and not re.fullmatch(r"https://[^\s/]+\.[^\s/]+(/\S*)?", spec["image"]):
            raise StickyError("The picture must be an address that starts with https://.")
        colour = values["colour"]
        if not isinstance(colour, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", colour):
            raise StickyError("The colour must look like #5865F2.")
        spec["colour"] = colour.lower()
    if not (spec["text"] or spec["title"] or spec["image"]):
        raise StickyError("Write a message first.")
    spec["after"] = _number(values, "after", "The number of messages", 1, MAX_AFTER)
    spec["wait"] = _number(values, "wait", "The number of seconds", MIN_WAIT, MAX_WAIT)
    if not isinstance(values["bots"], bool):
        raise StickyError("'bots' must be true or false.")
    spec["bots"] = values["bots"]
    return spec


def _fill(template: str, guild) -> str:
    values = {"server": guild.name, "members": f"{guild.member_count or 0:,}"}
    # In one go, so that a server called "{members}" stays what it is.
    return re.sub(r"\{(server|members)\}", lambda found: values[found[1]], template)


def compose(spec: dict, guild) -> dict:
    """It is posted again and again, so it never notifies anybody."""
    message = {"allowed_mentions": discord.AllowedMentions.none(), "silent": True}
    text = _fill(spec["text"], guild)
    if spec["style"] == "text":
        return {**message, "content": text[:2000]}
    embed = discord.Embed(
        title=_fill(spec["title"], guild)[:256] or None, description=text[:4096] or None,
        colour=int(spec["colour"][1:], 16),
    )
    if spec["image"]:
        embed.set_image(url=spec["image"])
    return {**message, "embed": embed}


def excerpt(spec: dict, limit: int = 80) -> str:
    text = " ".join((spec["title"] or spec["text"] or "Picture").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"
