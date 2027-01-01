"""Turning the operator's text into a Discord message."""

import re

import discord

MAX_LENGTH = 2000
PLACEHOLDERS = ("member", "name", "role", "invites", "server")
_PATTERN = re.compile(r"\{(" + "|".join(PLACEHOLDERS) + r")\}")


def plain(name: str) -> str:
    """A name that cannot format text, notify anybody or turn into a link."""
    text = discord.utils.escape_mentions(discord.utils.escape_markdown(" ".join(name.split()), ignore_links=False))
    return text.replace("/", "/\u200b")


def amount(number: int, word: str) -> str:
    return f"{number:,} {word}" if abs(number) == 1 else f"{number:,} {word}s"


def span(seconds: int) -> str:
    """A length of time in the largest unit that fits."""
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            return amount(seconds // size, word)
    return "less than a minute"


def reward_message(template: str, member, role, invites: int) -> dict:
    """The arguments for send(). Only the member who earned the role is notified."""
    known = {
        "member": member.mention, "name": plain(member.display_name), "role": plain(role.name),
        "invites": f"{invites:,}", "server": plain(member.guild.name),
    }
    # In one go, so that a name such as "{server}" stays what it is.
    text = _PATTERN.sub(lambda found: known[found[1]], template).strip()[:MAX_LENGTH]
    mentions = discord.AllowedMentions(everyone=False, roles=False, replied_user=False, users=[member])
    return {"content": text, "allowed_mentions": mentions}
