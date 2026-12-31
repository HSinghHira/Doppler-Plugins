"""Turning the operator's texts into Discord messages, and what the placeholders stand for."""

import re

import discord

from . import curve

MAX_LENGTH = 2000
# What the texts on a card can use. Messages know {player} as well.
PLACEHOLDERS = ("name", "username", "server", "level", "rank", "xp", "needed", "left", "total", "messages")
_PATTERN = re.compile(r"\{(player|" + "|".join(PLACEHOLDERS) + r")\}")


def plain(name: str) -> str:
    """A name that cannot format text, notify anybody or turn into a link."""
    text = discord.utils.escape_mentions(discord.utils.escape_markdown(" ".join(name.split()), ignore_links=False))
    return text.replace("/", "/\u200b")


def short(number: int) -> str:
    """1234 as 1,234, and 12345 as 12.3K."""
    if number < 10_000:
        return f"{number:,}"
    for size, letter in ((1_000_000, "M"), (1_000, "K")):
        if number >= size:
            return f"{number // (size // 10) / 10:.1f}".removesuffix(".0") + letter
    raise AssertionError


def values(name: str, username: str, server: str, xp: int, rank: int, messages: int) -> dict:
    now = curve.progress(xp)
    return {
        "player": name, "name": name, "username": username, "server": server, "level": str(now["level"]),
        "rank": str(rank), "xp": short(now["into"]), "needed": short(now["needed"]),
        "left": short(now["needed"] - now["into"]), "total": short(xp), "messages": short(messages),
    }


def fill_in(template: str, known: dict) -> str:
    # In one go, so that a name such as "{server}" stays what it is.
    return _PATTERN.sub(lambda found: known[found[1]], template)


def compose(template: str, member, known: dict, ping: bool) -> dict:
    """The arguments for send()."""
    safe = {**known, "player": member.mention, "name": plain(member.display_name), "username": plain(member.name)}
    mentions = discord.AllowedMentions(
        everyone=False, roles=False, replied_user=False, users=[member] if ping else False
    )
    return {"content": fill_in(template, safe).strip()[:MAX_LENGTH], "allowed_mentions": mentions}
