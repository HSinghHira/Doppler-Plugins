"""Where a ticket's conversation happens: a private thread, or a channel of its own."""

import re

import discord

# (attribute on discord.Permissions, name shown in Discord)
TICKET_CHANNEL_PERMISSIONS = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("send_messages_in_threads", "Send Messages in Threads"),
    ("create_private_threads", "Create Private Threads"),
    ("manage_threads", "Manage Threads"),
    ("embed_links", "Embed Links"),
    ("read_message_history", "Read Message History"),
)
CATEGORY_PERMISSIONS = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("embed_links", "Embed Links"),
    ("read_message_history", "Read Message History"),
    ("manage_channels", "Manage Channels"),
    ("manage_roles", "Manage Roles"),
)
POST_PERMISSIONS = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("embed_links", "Embed Links"),
)
MOVE_PERMISSIONS = (("view_channel", "View Channel"), ("manage_channels", "Manage Channels"))
MAX_CHANNELS_IN_CATEGORY = 50

# What people in a ticket may do. The bot can only pass on what it may do itself.
_PEOPLE = ("view_channel", "send_messages", "read_message_history", "attach_files", "embed_links", "add_reactions")
_BOT = (*_PEOPLE, "manage_channels", "manage_messages", "pin_messages")


def missing_permissions(channel, member, wanted) -> list[str]:
    granted = channel.permissions_for(member)
    return [name for attribute, name in wanted if not getattr(granted, attribute)]


def person_overwrite(place, me) -> discord.PermissionOverwrite:
    granted = place.permissions_for(me)
    # Side threads would escape the lock on a closed ticket.
    denied = {name: False for name in ("create_public_threads", "create_private_threads") if getattr(granted, name)}
    return discord.PermissionOverwrite(**{name: True for name in _PEOPLE if getattr(granted, name)}, **denied)


def new_channel_overwrites(category, guild, opener, roles) -> dict:
    granted = category.permissions_for(guild.me)
    person = person_overwrite(category, guild.me)
    return {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(**{name: True for name in _BOT if getattr(granted, name)}),
        **{role: person_overwrite(category, guild.me) for role in roles},
        opener: person,
    }


def overwrites_when(channel, guild, closed: bool) -> dict:
    """The channel's permissions with its members' right to write taken or given back."""
    overwrites = channel.overwrites
    for target, overwrite in overwrites.items():
        # Members who left the server come as plain objects.
        is_role = isinstance(target, discord.Role) or getattr(target, "type", None) is discord.Role
        if not is_role and target.id != guild.me.id:
            overwrite.send_messages = not closed
    return overwrites


def room_name(ticket: dict) -> str:
    """The name a ticket's thread or channel should have right now."""
    number, claimed = f"{ticket['id']:04d}", ticket["claimed_by_name"]
    if ticket["kind"] == "channel":
        state, person = ("claimed", claimed) if claimed else ("ticket", ticket["opener_name"])
        person = re.sub(r"[^\w]+", "-", person.lower()).strip("-")
        return f"{state}-{number}-{person}".rstrip("-")[:100]
    return f"ticket-{number} {f'({claimed}) ' if claimed else ''}{ticket['subject']}"[:100]
