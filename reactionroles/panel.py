"""What a panel is, and how it looks in Discord.

The buttons carry fixed custom ids and no callbacks: the cog answers them by
custom id, so they keep working after a restart or reload. Views are stopped
before they are sent, so that discord.py does not listen to them as well.
"""

import re
from dataclasses import dataclass

import discord

PREFIX = "reactionroles:"
REACTIONS, BUTTONS, DROPDOWN = "reactions", "buttons", "dropdown"
WAYS = (REACTIONS, BUTTONS, DROPDOWN)  # Any of them can be combined on one message.

MAX_PANELS = 25  # What Discord can suggest at once.
MAX_ROLES = 25  # What fits on one message, as buttons or in a dropdown menu.
MAX_REACTIONS = 20  # Discord's limit for different emojis on one message.
MAX_TEXT = 4096
MAX_TITLE = 100
MAX_FOOTER = 200
MAX_ADDRESS = 500
MAX_DESCRIPTION = 1000
MAX_LABEL = 80
MAX_ROLE_DESCRIPTION = 80
DEFAULT_COLOUR = 0x5865F2

UPLOAD = re.compile(r"upload:([0-9a-f]{32}\.(png|jpg|gif|webp))")
_CUSTOM_EMOJI = re.compile(r"<a?:\w{2,32}:(\d{15,20})>")


class RoleError(Exception):
    """An expected failure. The message is shown to whoever asked."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status  # For the dashboard page.


@dataclass(frozen=True)
class Entry:
    role_id: int  # 0 is an answer without a role, which only counts votes. Reactions only.
    label: str = ""  # Empty means the role's own name.
    emoji: str = ""
    description: str = ""
    removes: bool = False  # Takes the role away instead of giving it.

    @property
    def key(self) -> int:
        """Tells apart the answers that give and take the same role."""
        return -self.role_id if self.removes else self.role_id


@dataclass(frozen=True)
class Panel:
    title: str
    description: str = ""
    colour: int = DEFAULT_COLOUR
    style: str = BUTTONS  # One of WAYS, or several joined with "+".
    limit: int = 0  # 0 means as many as they like.
    entries: tuple[Entry, ...] = ()
    id: int = 0
    channel_id: int = 0
    message_id: int = 0
    footer: str = ""
    # The address of a picture, or "upload:" and the name of a stored one.
    image: str = ""
    thumbnail: str = ""

    @property
    def ways(self) -> frozenset[str]:
        return frozenset(self.style.split("+"))

    @property
    def uploads(self) -> dict[str, str]:
        """The stored pictures this panel shows, by the file name they get in Discord."""
        found = {name: UPLOAD.fullmatch(getattr(self, name)) for name in ("image", "thumbnail")}
        return {f"{name}.{match[2]}": match[1] for name, match in found.items() if match}

    def entry(self, key: int) -> Entry | None:
        return next((entry for entry in self.entries if entry.role_id and entry.key == key), None)

    def entry_for(self, emoji: str) -> Entry | None:
        key = emoji_key(emoji)
        return next((entry for entry in self.entries if emoji_key(entry.emoji) == key), None)


def emoji_key(emoji: str) -> str:
    """The same for every way Discord writes one emoji.

    A server emoji can be renamed, and some emojis come with or without the
    invisible character that asks for the coloured version.
    """
    custom = _CUSTOM_EMOJI.fullmatch(emoji)
    return custom[1] if custom else emoji.replace("\ufe0f", "")


def check_panel(panel: Panel):
    """Raise when Discord could not show the panel, or it would not be clear what a choice means."""
    roles = [entry.key for entry in panel.entries if entry.role_id]
    if len(roles) != len(set(roles)):
        raise RoleError("Every role can be on a panel only once, and once more to take it away.")
    if any(entry.removes and not entry.role_id for entry in panel.entries):
        raise RoleError("An answer that takes a role away needs a role.")
    if REACTIONS in panel.ways:
        if any(not entry.emoji for entry in panel.entries):
            raise RoleError("With emoji reactions, everything on the panel needs an emoji.")
        if len({emoji_key(entry.emoji) for entry in panel.entries}) != len(panel.entries):
            raise RoleError("Use a different emoji for every reaction.")
        if len(panel.entries) > MAX_REACTIONS:
            raise RoleError(f"Discord allows at most {MAX_REACTIONS} different reactions on a message.")
        if panel.limit > 1:
            raise RoleError("With emoji reactions, members can choose either one or as many as they like.")
        if any(not entry.role_id and not entry.label for entry in panel.entries):
            raise RoleError("An answer without a role needs a text.")
    elif len(roles) != len(panel.entries):
        raise RoleError("Answers without a role only work with emoji reactions.")
    # The button that opens the dropdown menu takes the place of one role.
    most = MAX_ROLES - 1 if panel.ways >= {BUTTONS, DROPDOWN} else MAX_ROLES
    if len(roles) > most:
        raise RoleError(f"A panel can have at most {most} roles. Create another panel.")
    if len(panel_embed(panel).description or "") > MAX_TEXT:
        raise RoleError("This is too much text for one message. Shorten the descriptions.")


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


def clean_style(ways) -> str:
    if not isinstance(ways, list) or not ways or any(way not in WAYS for way in ways):
        raise RoleError("Choose at least one way to answer: emoji reactions, buttons or a dropdown menu.")
    return "+".join(way for way in WAYS if way in ways)


def clean_picture(value: str, name: str) -> str:
    value = value.strip()
    if not value or UPLOAD.fullmatch(value):
        return value
    # Discord fetches the picture, not the bot.
    if len(value) > MAX_ADDRESS or not re.fullmatch(r"https://[^\s/]+\.[^\s/]+(/\S*)?", value):
        raise RoleError(f"{name} must be an address that starts with https://, or an uploaded picture.")
    return value


def _label(entry: Entry, role) -> str:
    return (entry.label or (f"Remove {role.name}" if entry.removes else role.name))[:MAX_LABEL]


def _mention(entry: Entry) -> str:
    return f"{'Remove ' if entry.removes else ''}<@&{entry.role_id}>"


def panel_embed(panel: Panel) -> discord.Embed:
    lines = []
    for entry in panel.entries:
        if REACTIONS in panel.ways:
            name = entry.label or _mention(entry)
            lines.append(f"{entry.emoji} {name}" + (f": {entry.description}" if entry.description else ""))
        elif BUTTONS in panel.ways and entry.description:
            # A dropdown menu shows the descriptions itself; buttons have no room for them.
            lines.append(f"{_mention(entry)}: {entry.description}")
    text = "\n\n".join(part for part in (panel.description, "\n".join(lines)) if part)
    embed = discord.Embed(title=panel.title, description=text or None, colour=panel.colour)
    if panel.footer:
        embed.set_footer(text=panel.footer)
    # Uploaded pictures are sent along as files, which Discord addresses by name.
    shown = {name.split(".")[0]: f"attachment://{name}" for name in panel.uploads}
    if panel.image:
        embed.set_image(url=shown.get("image", panel.image))
    if panel.thumbnail:
        embed.set_thumbnail(url=shown.get("thumbnail", panel.thumbnail))
    return embed


def panel_view(panel: Panel, guild, preview: bool = False) -> discord.ui.View | None:
    """The public buttons, or None for a panel that has none."""
    roles = [(entry, guild.get_role(entry.role_id)) for entry in panel.entries]
    roles = [(entry, role) for entry, role in roles if role is not None]
    if not roles or panel.ways == {REACTIONS}:
        return None
    view = discord.ui.View(timeout=None)
    if BUTTONS in panel.ways:
        for index, (entry, role) in enumerate(roles):
            view.add_item(discord.ui.Button(
                label=_label(entry, role), emoji=entry.emoji or None, style=discord.ButtonStyle.secondary,
                custom_id=f"{PREFIX}{'drop' if entry.removes else 'role'}:{role.id}", disabled=preview, row=index // 5,
            ))
    if DROPDOWN in panel.ways:
        view.add_item(discord.ui.Button(
            label="Choose roles", emoji="📋", style=discord.ButtonStyle.primary, custom_id=f"{PREFIX}open",
            disabled=preview,
        ))
        if preview and BUTTONS not in panel.ways:
            view.add_item(_menu(panel, roles, set(), disabled=True))
    view.stop()
    return view


def _menu(panel: Panel, roles, held: set[int], disabled: bool = False) -> discord.ui.Select:
    # Somebody may hold more than the limit, because it was lowered or staff
    # gave them roles. Discord refuses more preselected options than the maximum.
    # Answers that take a role away are not choices, so they do not count.
    removing = sum(entry.removes for entry, _ in roles)
    most = min(len(roles), max(panel.limit or len(roles), len(held)) + removing)
    return discord.ui.Select(
        custom_id=f"{PREFIX}choose:{panel.id}", placeholder="Choose your roles", min_values=0, max_values=most,
        disabled=disabled, options=[
            discord.SelectOption(
                label=_label(entry, role), value=str(entry.key), description=entry.description or None,
                emoji=entry.emoji or None, default=not entry.removes and role.id in held,
            ) for entry, role in roles
        ],
    )


def menu_view(panel: Panel, roles, held: set[int]) -> discord.ui.View:
    """The private dropdown menu, with the member's current roles already selected."""
    view = discord.ui.View(timeout=None)
    view.add_item(_menu(panel, roles, held))
    view.stop()
    return view
