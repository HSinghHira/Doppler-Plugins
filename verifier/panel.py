"""The panel's contents: defaults, validation and the Discord embed."""

import re

import discord

from .errors import VerifierError

MAX_TITLE = 200
MAX_DESCRIPTION = 2000
MAX_LABEL = 80

_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")

DEFAULT_PANEL = {
    "title": "Verify to join the server",
    "description": "Press the button below and follow the short check to see the rest of the server.\n\n"
                   "We never ask you to open a link, scan a QR code or share your password.",
    "colour": "#57F287",
    "button": "Verify",
}


def _text(value, name: str, limit: int, required: bool = False) -> str:
    if not isinstance(value, str):
        raise VerifierError(f"{name} must be text.")
    value = value.strip()
    if required and not value:
        raise VerifierError(f"{name} cannot be empty.")
    if len(value) > limit:
        raise VerifierError(f"{name} can have at most {limit} characters.")
    return value


def validate_panel(raw) -> dict:
    """A clean copy of the panel, or a VerifierError that says what is wrong."""
    if not isinstance(raw, dict):
        raise VerifierError("The panel must be a JSON object.")
    colour = raw.get("colour")
    if not isinstance(colour, str) or not _COLOUR.fullmatch(colour):
        raise VerifierError("The colour must look like #57F287.")
    return {
        "title": _text(raw.get("title"), "The title", MAX_TITLE, required=True),
        "description": _text(raw.get("description", ""), "The description", MAX_DESCRIPTION),
        "colour": colour.upper(),
        "button": _text(raw.get("button"), "The button text", MAX_LABEL, required=True),
    }


def panel_embed(panel: dict) -> discord.Embed:
    return discord.Embed(
        title=panel["title"], description=panel["description"] or None, colour=int(panel["colour"][1:], 16)
    )
