"""What can be counted, and counting it."""

from dataclasses import dataclass

import discord

from .names import COUNT


@dataclass(frozen=True)
class Kind:
    name: str
    group: str
    template: str
    hint: str


KINDS = {
    "members": Kind("All members", "Members", "👥 Members: {count}", "People and bots together."),
    "humans": Kind("People", "Members", "🧑 People: {count}", "All members except bots."),
    "bots": Kind("Bots", "Members", "🤖 Bots: {count}", "Only bots."),
    "online": Kind("Online now", "Members", "🟢 Online: {count}",
                   "An estimate by Discord, which includes bots and lags a few minutes behind."),
    "voice": Kind("In voice now", "Members", "🔊 In voice: {count}",
                  "People in voice and stage channels, without bots."),
    "role": Kind("Members with a role", "Members", "🎭 {role}: {count}", "Everybody who has the role you choose."),
    "goal": Kind("Next member goal", "Members", "🎯 Goal: {count}",
                 "The next round number of members, such as 500. It moves on by itself when you reach it."),
    "boosts": Kind("Boosts", "Boosts", "🚀 Boosts: {count}", "How many boosts the server has right now."),
    "boost_level": Kind("Boost level", "Boosts", "💎 Boost level: {count}", "From 0 to 3."),
    "channels": Kind("All channels", "Server", "💬 Channels: {count}", "Without categories and these counters."),
    "text_channels": Kind("Text channels", "Server", "📝 Text channels: {count}",
                          "Includes announcement channels and forums."),
    "voice_channels": Kind("Voice channels", "Server", "🎙️ Voice channels: {count}",
                           "Includes stages, but not these counters."),
    "roles": Kind("Roles", "Server", "🏷️ Roles: {count}", "Without @everyone."),
    "emojis": Kind("Emojis", "Server", "😀 Emojis: {count}", "The server's own emojis."),
    "stickers": Kind("Stickers", "Server", "✨ Stickers: {count}", "The server's own stickers."),
}
PRESETS = {
    "members": ("Members", ("members", "humans", "bots")),
    "community": ("Community", ("members", "online", "voice", "boosts")),
    "growth": ("Growth", ("members", "goal", "boosts", "boost_level")),
}
_STEPS = (10, 25, 50, 75, 100, 150, 200, 250, 300, 400, 500, 600, 750, 1000)


def next_goal(members: int) -> int:
    """The next round number above this one."""
    size = 1
    while members >= 1000 * size:
        size *= 10
    return next(step * size for step in _STEPS if step * size > members)


def standard_template(kind: str, role=None) -> str:
    template = KINDS[kind].template
    if role is None:
        return template
    name = " ".join(role.name.replace(COUNT, "").split())
    return template.replace("{role}", name[:50])


def count(guild: discord.Guild, kind: str, role, counters: set[int], online: int | None) -> int | None:
    """The number, or None while it is unknown. `counters` are this plugin's own channels, which do not count."""
    if kind == "online":
        return online
    if kind in ("humans", "bots", "role"):
        if not guild.chunked:
            return None   # The list of members is still arriving, so this would be too low.
        if kind == "role":
            return None if role is None else sum(role in member.roles for member in guild.members)
        return sum(member.bot is (kind == "bots") for member in guild.members)
    if kind in ("members", "goal"):
        members = guild.member_count
        return members if members is None or kind == "members" else next_goal(members)
    if kind == "boosts":
        return guild.premium_subscription_count
    if kind == "boost_level":
        return int(guild.premium_tier)
    if kind == "roles":
        return len(guild.roles) - 1
    if kind in ("emojis", "stickers"):
        return len(getattr(guild, kind))

    channels = [c for c in guild.channels if c.id not in counters and not isinstance(c, discord.CategoryChannel)]
    spoken = [c for c in channels if isinstance(c, (discord.VoiceChannel, discord.StageChannel))]
    if kind == "voice":
        return sum(not member.bot for channel in spoken for member in channel.members)
    return len({"channels": channels, "voice_channels": spoken}.get(kind, [c for c in channels if c not in spoken]))
