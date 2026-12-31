"""The panel's contents: defaults, validation and the Discord embed."""

import re
import secrets
import unicodedata

import discord

from .errors import TicketError

MAX_PANELS = 10
MAX_CATEGORIES = 10
MAX_NAME = 50
MAX_TITLE = 200
MAX_DESCRIPTION = 2000
MAX_LABEL = 80
MAX_CATEGORY_DESCRIPTION = 200
MAX_EMOJI = 64
MAX_GREETING = 1000
MAX_ROLES = 5
MAX_PLACEHOLDER = 100

_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
_ID = re.compile(r"[0-9]{1,20}")
_KEY = re.compile(r"[a-z0-9]{1,16}")
_CUSTOM_EMOJI = re.compile(r"<a?:[A-Za-z0-9_]{2,32}:[0-9]{15,20}>")

PARENTS = ("open_parent", "claimed_parent", "closed_parent")
# What panels and categories made with an older version do not have yet.
_PANEL_DEFAULTS = {
    "name": "Tickets", "style": "buttons", "placeholder": "", "place": "threads", **dict.fromkeys(PARENTS, ""),
}
_CATEGORY_DEFAULTS = {"greeting": "", "roles": []}

DEFAULT_PANEL = {
    **_PANEL_DEFAULTS,
    "title": "Need help?",
    "description": "Pick a category below to open a private ticket with the support team.",
    "colour": "#5865F2",
    "categories": [
        {
            **_CATEGORY_DEFAULTS, "key": "general", "label": "General support", "emoji": "💬",
            "description": "Questions and problems.",
        },
    ],
}


def complete(panel: dict | None) -> dict | None:
    """A stored panel with everything this version knows about."""
    if panel is None:
        return None
    categories = [{**_CATEGORY_DEFAULTS, **category} for category in panel["categories"]]
    return {**_PANEL_DEFAULTS, **panel, "categories": categories}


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


def _choice(value, name: str, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise TicketError(f"{name} must be one of: {', '.join(allowed)}.")
    return value


def _discord_id(value, name: str) -> str:
    """An id as text, or nothing."""
    if value in ("", None):
        return ""
    if not isinstance(value, str) or not _ID.fullmatch(value) or int(value) >= 2**63:
        raise TicketError(f"{name} is not a valid Discord ID.")
    return value


def _roles(value, name: str) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_ROLES:
        raise TicketError(f"{name} can have at most {MAX_ROLES} staff roles.")
    roles = [_discord_id(role, f"{name}: a staff role") for role in value]
    if "" in roles or len(set(roles)) != len(roles):
        raise TicketError(f"{name}: every staff role must be chosen once.")
    return roles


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
            "greeting": _text(category.get("greeting", ""), f"{name}: the opening message", MAX_GREETING),
            "roles": _roles(category.get("roles", []), name),
        })

    place = _choice(raw.get("place", "threads"), "Where tickets open", ("threads", "channels"))
    parents = {key: _discord_id(raw.get(key), "A Discord category") for key in PARENTS}
    if place == "channels" and not parents["open_parent"]:
        raise TicketError("Choose the Discord category in which new ticket channels are created.")

    return {
        "name": _text(raw.get("name", "Tickets"), "The panel's name", MAX_NAME, required=True),
        "style": _choice(raw.get("style", "buttons"), "The style", ("buttons", "dropdown")),
        "placeholder": _text(raw.get("placeholder", ""), "The text in the menu", MAX_PLACEHOLDER),
        "place": place,
        **parents,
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
