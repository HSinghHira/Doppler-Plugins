"""Puts changes into words. Nothing here talks to Discord."""

import discord

MAX_NAME = 100
MAX_TEXT = 300
MAX_LISTED = 20

# Where discord.py's name for a permission is not what Discord's settings call it.
PERMISSION_NAMES = {
    "read_messages": "View Channel",
    "manage_guild": "Manage Server",
    "moderate_members": "Timeout Members",
    "send_tts_messages": "Send Text-to-Speech Messages",
    "external_emojis": "Use External Emojis",
    "external_stickers": "Use External Stickers",
    "stream": "Video",
    "use_voice_activation": "Use Voice Activity",
    "view_guild_insights": "View Server Insights",
    "use_embedded_activities": "Use Activities",
}

CHANNEL_KINDS = {
    "text": "Text channel",
    "news": "Announcement channel",
    "voice": "Voice channel",
    "stage_voice": "Stage channel",
    "category": "Category",
    "forum": "Forum",
    "media": "Media channel",
}

ROLE_ATTRIBUTES = (
    "name", "colour", "secondary_colour", "tertiary_colour", "hoist", "mentionable", "icon", "unicode_emoji",
    "permissions",
)


def plain(text: str | None, limit: int = MAX_NAME) -> str:
    """Other people's text on one line, without formatting or disguised links."""
    text = " ".join((text or "").split())
    if len(text) > limit:
        text = text[:limit - 1] + "…"
    return discord.utils.escape_markdown(text, ignore_links=False) or "none"


def moment(when) -> str:
    return discord.utils.format_dt(when, "R") if when else "unknown"


def person(user) -> str:
    # The name too, as Discord shows only a number for somebody who is gone.
    return f"{user.mention} ({plain(user.name)})"


def role_name(role) -> str:
    name = plain(role.name)
    return name if name.startswith("@") else f"@{name}"


def role_list(roles) -> str:
    """Roles as mentions, highest first."""
    roles = sorted((role for role in roles if not role.is_default()), key=lambda role: role.position, reverse=True)
    listed = ", ".join(role.mention for role in roles[:MAX_LISTED])
    more = len(roles) - MAX_LISTED
    return (f"{listed} and {more} more" if more > 0 else listed) or "none"


def channel_name(channel) -> str:
    return plain(channel.name) if channel.type is discord.ChannelType.category else f"#{plain(channel.name)}"


def channel_kind(channel) -> str:
    return CHANNEL_KINDS.get(channel.type.name, "Channel")


def category_name(channel) -> str:
    if channel.category_id is None:
        return "none"
    return plain(channel.category.name) if channel.category else "a deleted category"


def permission_name(name: str) -> str:
    return PERMISSION_NAMES.get(name) or name.replace("_", " ").title()


def _permission_list(names) -> str:
    return ", ".join(permission_name(name) for name in names)


def _changed(label: str, before: str, after: str) -> str:
    return f"**{label}:** {before} → {after}"


def _yes(value) -> str:
    return "yes" if value else "no"


def _colours(role) -> str:
    colours = [role.colour, role.secondary_colour, role.tertiary_colour]
    return ", ".join(str(colour) for colour in colours if colour is not None and colour.value) or "none"


def role_changes(before: discord.Role, after: discord.Role) -> list[str]:
    """What is different. A role that only moved gives nothing, as moving one role moves many."""
    lines = []
    if before.name != after.name:
        lines.append(_changed("Name", plain(before.name), plain(after.name)))
    if _colours(before) != _colours(after):
        lines.append(_changed("Colour", _colours(before), _colours(after)))
    if before.hoist != after.hoist:
        lines.append(_changed("Shown separately", _yes(before.hoist), _yes(after.hoist)))
    if before.mentionable != after.mentionable:
        lines.append(_changed("Anyone can mention it", _yes(before.mentionable), _yes(after.mentionable)))
    if before.display_icon != after.display_icon:
        lines.append("**Icon:** changed" if after.display_icon else "**Icon:** removed")
    old, new = dict(before.permissions), dict(after.permissions)
    if granted := [name for name in new if new[name] and not old[name]]:
        lines.append(f"**Permissions added:** {_permission_list(granted)}")
    if revoked := [name for name in new if old[name] and not new[name]]:
        lines.append(f"**Permissions removed:** {_permission_list(revoked)}")
    return lines


def channel_changes(before, after) -> list[str]:
    """What is different apart from permissions. A channel that only moved gives nothing."""
    lines = []
    if before.name != after.name:
        lines.append(_changed("Name", plain(before.name), plain(after.name)))
    if before.type != after.type:
        lines.append(_changed("Type", channel_kind(before), channel_kind(after)))
    if before.category_id != after.category_id:
        lines.append(_changed("Category", category_name(before), category_name(after)))
    for attribute, label, show in (
        ("topic", "Topic", lambda value: plain(value, MAX_TEXT)),
        ("nsfw", "Age-restricted", _yes),
        ("slowmode_delay", "Slowmode", lambda value: f"{value} seconds" if value else "off"),
        ("bitrate", "Bitrate", lambda value: f"{value // 1000} kbps"),
        ("user_limit", "User limit", lambda value: str(value or "none")),
    ):
        old, new = getattr(before, attribute, None), getattr(after, attribute, None)
        # An empty topic can be "" or None, and a kind of channel may lack the attribute.
        if (old or None) != (new or None) and hasattr(before, attribute) and hasattr(after, attribute):
            lines.append(_changed(label, show(old), show(new)))
    return lines


def overwrite_changes(before, after) -> list[str]:
    """Permissions that differ, one line for each role or member."""
    old = {target.id: (target, overwrite) for target, overwrite in before.overwrites.items()}
    new = {target.id: (target, overwrite) for target, overwrite in after.overwrites.items()}
    nothing = discord.PermissionOverwrite()
    lines = []
    for target_id in dict.fromkeys([*old, *new]):
        target = (new.get(target_id) or old[target_id])[0]
        is_role = isinstance(target, discord.Role) or getattr(target, "type", None) is discord.Role
        if is_role and after.guild.get_role(target_id) is None:
            continue  # Deleting a role clears it from every channel. The deletion itself is logged.
        previous = dict(old[target_id][1] if target_id in old else nothing)
        current = dict(new[target_id][1] if target_id in new else nothing)
        parts = []
        for value, label in ((True, "✅"), (False, "❌"), (None, "➖")):
            names = [
                name for name, _ in discord.Permissions() if current[name] is value and previous[name] is not value
            ]
            if names:
                parts.append(f"{label} {_permission_list(names)}")
        if not parts:
            continue
        if target_id == after.guild.id:
            who = "@everyone"
        else:
            who = f"<@&{target_id}>" if is_role else f"<@{target_id}>"
        lines.append(f"{who}: {' '.join(parts)}")
    return lines
