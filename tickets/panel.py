"""The panel's contents: defaults, validation and the Discord embed."""

import re
import secrets
import unicodedata

import discord

from .errors import TicketError

MAX_CATEGORIES = 5
MAX_TITLE = 200
MAX_DESCRIPTION = 2000
MAX_LABEL = 80
MAX_CATEGORY_DESCRIPTION = 200
MAX_EMOJI = 64

_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
_KEY = re.compile(r"[a-z0-9]{1,16}")
_CUSTOM_EMOJI = re.compile(r"<a?:[A-Za-z0-9_]{2,32}:[0-9]{15,20}>")

DEFAULT_PANEL = {
    "title": "Need help?",
    "description": "Pick a category below to open a private ticket with the support team.",
    "colour": "#5865F2",
    "categories": [
        {"key": "general", "label": "General support", "emoji": "💬", "description": "Questions and problems."},
    ],
}


def _text(value, name: str, limit: int, required: bool = False) -> str:
    if not isinstance(value, str):
        raise TicketError(f"{name} must be text.")
    value = value.strip()
    if required and not value:
        raise TicketError(f"{name} cannot be empty.")
    if len(value) > limit:
        raise TicketError(f"{name} can have at most {limit} characters.")
    return value


def _is_emoji(value: str) -> bool:
    if _CUSTOM_EMOJI.fullmatch(value):
        return True
    if len(value) > 16:
        return False
    # "So" covers pictographs and flags, "Me" the keycap that turns a digit into an emoji.
    categories = {unicodedata.category(character) for character in value}
    return bool(categories & {"So", "Me"}) and not categories & {"Lu", "Ll", "Lo", "Zs", "Cc", "Cn"}


def validate_panel(raw) -> dict:
    """A clean copy of the panel, or a TicketError that says what is wrong."""
    if not isinstance(raw, dict):
        raise TicketError("The panel must be a JSON object.")

    colour = raw.get("colour")
    if not isinstance(colour, str) or not _COLOUR.fullmatch(colour):
        raise TicketError("The colour must look like #5865F2.")

    raw_categories = raw.get("categories")
    if not isinstance(raw_categories, list) or not 1 <= len(raw_categories) <= MAX_CATEGORIES:
        raise TicketError(f"A panel needs between 1 and {MAX_CATEGORIES} categories.")

    categories, keys, labels = [], set(), set()
    for number, category in enumerate(raw_categories, start=1):
        name = f"Category {number}"
        if not isinstance(category, dict):
            raise TicketError(f"{name} must be a JSON object.")
        label = _text(category.get("label"), f"{name}: the label", MAX_LABEL, required=True)
        if label.casefold() in labels:
            raise TicketError(f"{name}: the label {label!r} is used twice.")
        emoji = _text(category.get("emoji", ""), f"{name}: the emoji", MAX_EMOJI)
        if emoji and not _is_emoji(emoji):
            raise TicketError(f"{name}: use one emoji, or a server emoji written as <:name:id>.")
        # The key ties existing tickets to a category whose label was changed.
        key = category.get("key") or secrets.token_hex(4)
        if not isinstance(key, str) or not _KEY.fullmatch(key) or key in keys:
            raise TicketError(f"{name} has an invalid key.")
        labels.add(label.casefold())
        keys.add(key)
        categories.append({
            "key": key,
            "label": label,
            "emoji": emoji,
            "description": _text(
                category.get("description", ""), f"{name}: the description", MAX_CATEGORY_DESCRIPTION
            ),
        })

    return {
        "title": _text(raw.get("title"), "The title", MAX_TITLE, required=True),
        "description": _text(raw.get("description", ""), "The description", MAX_DESCRIPTION),
        "colour": colour.upper(),
        "categories": categories,
    }


def panel_embed(panel: dict) -> discord.Embed:
    embed = discord.Embed(
        title=panel["title"],
        description=panel["description"] or None,
        colour=int(panel["colour"][1:], 16),
    )
    for category in panel["categories"]:
        if category["description"]:
            embed.add_field(
                name=f"{category['emoji']} {category['label']}".strip(),
                value=category["description"],
                inline=False,
            )
    return embed
