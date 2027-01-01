"""What a backup holds, read from Discord's cache. A backup is plain data that can be written as JSON."""

import discord

CATEGORY, TEXT, NEWS, VOICE, STAGE, FORUM, MEDIA = "category", "text", "news", "voice", "stage", "forum", "media"
TALK, POSTS = (VOICE, STAGE), (FORUM, MEDIA)

_KINDS = {
    discord.ChannelType.category: CATEGORY, discord.ChannelType.text: TEXT, discord.ChannelType.news: NEWS,
    discord.ChannelType.voice: VOICE, discord.ChannelType.stage_voice: STAGE, discord.ChannelType.forum: FORUM,
    discord.ChannelType.media: MEDIA,
}
_WRITTEN = ("topic", "nsfw", "slowmode_delay", "default_auto_archive_duration", "default_thread_slowmode_delay")
_SPOKEN = ("nsfw", "bitrate", "user_limit", "rtc_region", "video_quality_mode")
# What can be set when a channel is made and changed later, by kind.
OPTIONS = {CATEGORY: (), TEXT: _WRITTEN, NEWS: _WRITTEN, VOICE: _SPOKEN, STAGE: _SPOKEN, FORUM: _WRITTEN,
           MEDIA: _WRITTEN}


def _plain(value):
    return getattr(value, "value", value)   # Discord's choices are enums.


def _channel(channel) -> dict | None:
    kind = _KINDS.get(channel.type)
    if kind is None:
        return None
    rules = []
    for target, overwrite in channel.overwrites.items():
        allow, deny = overwrite.pair()
        # Somebody who is not on the server arrives as an Object that knows its type.
        is_role = isinstance(target, discord.Role) or getattr(target, "type", None) is discord.Role
        rules.append([is_role, target.id, allow.value, deny.value])
    found = {
        "id": channel.id, "kind": kind, "name": channel.name, "position": channel.position,
        "parent": channel.category_id or 0, "rules": sorted(rules),
    }
    for option in OPTIONS[kind]:
        found[option] = _plain(getattr(channel, option, None))
    if "topic" in found:
        found["topic"] = found["topic"] or ""
    if kind in POSTS:
        emoji = channel.default_reaction_emoji
        found |= {
            "layout": _plain(channel.default_layout), "sort": _plain(channel.default_sort_order),
            "reaction": str(emoji) if emoji else "",
            "tags": [[tag.name, tag.moderated, str(tag.emoji) if tag.emoji else ""] for tag in channel.available_tags],
        }
    return found


def _role(role) -> dict:
    def number(colour):
        return None if colour is None else colour.value

    return {
        "id": role.id, "name": role.name, "position": role.position, "permissions": role.permissions.value,
        "colours": [role.colour.value, number(role.secondary_colour), number(role.tertiary_colour)],
        "hoist": role.hoist, "mentionable": role.mentionable, "emoji": role.unicode_emoji or "",
        "managed": role.managed, "default": role.is_default(), "members": [],
    }


def take(guild, *, members: bool = False, skip=frozenset()) -> dict:
    """The server as it is now. `skip` are channels that another plugin makes and deletes by itself."""
    roles = {role.id: _role(role) for role in sorted(guild.roles)}
    if members:
        for member in guild.members:
            for role in member.roles:
                if role.id in roles and not role.is_default() and not role.managed:
                    roles[role.id]["members"].append(member.id)
        for role in roles.values():
            role["members"].sort()
    channels = [_channel(channel) for channel in guild.channels if channel.id not in skip]
    channels = [channel for channel in channels if channel]
    # Categories first, then as Discord shows them.
    channels.sort(key=lambda one: (one["kind"] != CATEGORY, one["position"], one["id"]))
    return {"roles": list(roles.values()), "channels": channels}


def people(guild) -> dict[int, tuple[float, set[int]]]:
    """When everybody joined, and their roles."""
    return {
        member.id: (member.joined_at.timestamp() if member.joined_at else float("inf"),
                    {role.id for role in member.roles})
        for member in guild.members
    }
