"""What the information commands show."""

import discord

from .moderation import Moderation, plain

BLUE = discord.Colour(0x5865F2)


def _moment(at) -> str:
    return f"{discord.utils.format_dt(at, 'D')} ({discord.utils.format_dt(at, 'R')})" if at else "unknown"


def _roles(roles) -> str:
    """The highest roles, as many as fit in a field."""
    mentions = [role.mention for role in sorted(roles, reverse=True) if not role.is_default()]
    more = f" and {len(mentions) - 30} more" if len(mentions) > 30 else ""
    return " ".join(mentions[:30]) + more or "None"


async def about_user(moderation: Moderation, user, staff: bool) -> discord.Embed:
    """`staff` also see the history, which is nobody else's business."""
    embed = discord.Embed(title=plain(user.display_name, 200), colour=BLUE)
    embed.add_field(name="Username", value=plain(user.name))
    embed.add_field(name="ID", value=f"`{user.id}`")
    embed.add_field(name="Account created", value=_moment(user.created_at), inline=False)
    if isinstance(user, discord.User):
        embed.add_field(name="Joined", value="Not on this server", inline=False)
    else:
        embed.add_field(name="Joined", value=_moment(user.joined_at), inline=False)
        embed.add_field(name="Roles", value=_roles(user.roles), inline=False)
    if staff:
        count = await moderation.store.count(user.id)
        names = {"warn": "warnings", "mute": "mutes", "kick": "kicks", "ban": "bans"}
        text = ", ".join(f"{count[action]} {name}" for action, name in names.items() if count.get(action))
        embed.add_field(name="History", value=text or "Nothing", inline=False)
        if getattr(user, "timed_out_until", None) and user.is_timed_out():
            embed.add_field(name="Muted until", value=_moment(user.timed_out_until), inline=False)
    if user.display_avatar:
        embed.set_thumbnail(url=user.display_avatar.url)
    return embed


def about_role(role: discord.Role) -> discord.Embed:
    granted = [name.replace("_", " ").title() for name, allowed in role.permissions if allowed]
    embed = discord.Embed(title=plain(role.name, 200), colour=role.colour)
    embed.add_field(name="ID", value=f"`{role.id}`")
    embed.add_field(name="Members", value=str(len(role.members)))
    embed.add_field(name="Colour", value=str(role.colour))
    embed.add_field(name="Shown separately", value="Yes" if role.hoist else "No")
    embed.add_field(name="Can be mentioned", value="Yes" if role.mentionable else "No")
    embed.add_field(name="Created", value=_moment(role.created_at), inline=False)
    embed.add_field(name="Permissions", value=", ".join(granted)[:1000] or "None", inline=False)
    return embed


def about_server(guild: discord.Guild) -> discord.Embed:
    embed = discord.Embed(title=plain(guild.name, 200), colour=BLUE)
    embed.add_field(name="ID", value=f"`{guild.id}`")
    embed.add_field(name="Owner", value=f"<@{guild.owner_id}>")
    embed.add_field(name="Members", value=str(guild.member_count))
    embed.add_field(name="Text channels", value=str(len(guild.text_channels)))
    embed.add_field(name="Voice channels", value=str(len(guild.voice_channels)))
    embed.add_field(name="Roles", value=str(len(guild.roles) - 1))
    embed.add_field(name="Boosts", value=f"{guild.premium_subscription_count or 0} (level {guild.premium_tier})")
    embed.add_field(name="Created", value=_moment(guild.created_at), inline=False)
    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
    return embed
