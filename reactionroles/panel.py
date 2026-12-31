"""What a panel is, and how it looks in Discord.

The buttons carry fixed custom ids and no callbacks: the cog answers them by
custom id, so they keep working after a restart or reload. Views are stopped
before they are sent, so that discord.py does not listen to them as well.
"""

import re
from dataclasses import dataclass

import discord

PREFIX = "reactionroles:"
BUTTONS, DROPDOWN = "buttons", "dropdown"

MAX_PANELS = 25  # What Discord can suggest at once.
MAX_ROLES = 25  # What fits on one message, as buttons or in a dropdown menu.
MAX_TITLE = 100
MAX_DESCRIPTION = 1000
MAX_LABEL = 80
MAX_ROLE_DESCRIPTION = 80
DEFAULT_COLOUR = 0x5865F2

_CUSTOM_EMOJI = re.compile(r"<a?:\w{2,32}:(\d{15,20})>")


class RoleError(Exception):
    """An expected failure. The message is shown to whoever asked."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Entry:
    role_id: int
    label: str = ""  # Empty means the role's own name.
    emoji: str = ""
    description: str = ""


@dataclass(frozen=True)
class Panel:
    title: str
    description: str = ""
    colour: int = DEFAULT_COLOUR
    style: str = BUTTONS
    limit: int = 0  # 0 means as many as they like.
    entries: tuple[Entry, ...] = ()
    id: int = 0
    channel_id: int = 0
    message_id: int = 0

    def entry(self, role_id: int) -> Entry | None:
        return next((entry for entry in self.entries if entry.role_id == role_id), None)


def clean_text(value: str, name: str, limit: int, required: bool = False) -> str:
    """Trimmed text, with a typed \\n as a line break and a single - as nothing."""
    value = value.replace("\\n", "\n").strip()
    if value == "-":
        value = ""
    if required and not value:
        raise RoleError(f"{name} cannot be empty.")
    if len(value) > limit:
        raise RoleError(f"{name} can have at most {limit} characters.")
    return value


def clean_line(value: str, name: str, limit: int, required: bool = False) -> str:
    return clean_text(" ".join(value.replace("\\n", " ").split()), name, limit, required)


def clean_colour(value: str) -> int:
    if not re.fullmatch(r"#?[0-9a-fA-F]{6}", value.strip()):
        raise RoleError("The colour must look like #5865F2.")
    return int(value.strip().lstrip("#"), 16)


def clean_emoji(value: str, bot) -> str:
    """Catches the usual mistakes. Discord itself judges the rest when it shows the preview."""
    value = value.strip()
    if value in ("", "-"):
        return ""
    custom = _CUSTOM_EMOJI.fullmatch(value)
    if custom:
        if bot.get_emoji(int(custom[1])) is None:
            raise RoleError("I can only use emojis from this server.")
    elif len(value) > 32 or re.search(r"[A-Za-z\s]", value):
        raise RoleError("Enter a single emoji, chosen from Discord's emoji picker.")
    return value


def _label(entry: Entry, role) -> str:
    return (entry.label or role.name)[:MAX_LABEL]


def panel_embed(panel: Panel) -> discord.Embed:
    # A dropdown menu shows the descriptions itself; buttons have no room for them.
    lines = [
        f"<@&{entry.role_id}>: {entry.description}"
        for entry in panel.entries if entry.description and panel.style == BUTTONS
    ]
    text = "\n\n".join(part for part in (panel.description, "\n".join(lines)) if part)
    return discord.Embed(title=panel.title, description=text or None, colour=panel.colour)


def panel_view(panel: Panel, guild, preview: bool = False) -> discord.ui.View | None:
    """The public buttons, or None while the panel has no roles."""
    roles = [(entry, guild.get_role(entry.role_id)) for entry in panel.entries]
    roles = [(entry, role) for entry, role in roles if role is not None]
    if not roles:
        return None
    view = discord.ui.View(timeout=None)
    if panel.style == DROPDOWN:
        view.add_item(discord.ui.Button(
            label="Choose roles", emoji="📋", style=discord.ButtonStyle.primary, custom_id=f"{PREFIX}open",
            disabled=preview,
        ))
        if preview:
            view.add_item(_menu(panel, roles, set(), disabled=True))
    else:
        for index, (entry, role) in enumerate(roles):
            view.add_item(discord.ui.Button(
                label=_label(entry, role), emoji=entry.emoji or None, style=discord.ButtonStyle.secondary,
                custom_id=f"{PREFIX}role:{role.id}", disabled=preview, row=index // 5,
            ))
    view.stop()
    return view


def _menu(panel: Panel, roles, held: set[int], disabled: bool = False) -> discord.ui.Select:
    # Somebody may hold more than the limit, because it was lowered or staff
    # gave them roles. Discord refuses more preselected options than the maximum.
    most = min(len(roles), max(panel.limit or len(roles), len(held)))
    return discord.ui.Select(
        custom_id=f"{PREFIX}choose:{panel.id}", placeholder="Choose your roles", min_values=0, max_values=most,
        disabled=disabled, options=[
            discord.SelectOption(
                label=_label(entry, role), value=str(role.id), description=entry.description or None,
                emoji=entry.emoji or None, default=role.id in held,
            ) for entry, role in roles
        ],
    )


def menu_view(panel: Panel, roles, held: set[int]) -> discord.ui.View:
    """The private dropdown menu, with the member's current roles already selected."""
    view = discord.ui.View(timeout=None)
    view.add_item(_menu(panel, roles, held))
    view.stop()
    return view
