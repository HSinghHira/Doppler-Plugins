"""Turning the operator's texts into Discord messages."""

import re
from urllib.parse import urlsplit

import discord

MAX_LENGTH = 2000
DEFAULT_COLOR = 0x4F46E5


def plain(name: str) -> str:
    """A name that cannot format text, notify anybody or turn into a link.

    Names are chosen by strangers and end up in a public channel. Spammers
    join with an invite link as their name for exactly that reason.
    """
    text = discord.utils.escape_mentions(discord.utils.escape_markdown(" ".join(name.split()), ignore_links=False))
    return text.replace("/", "/\u200b")


def fill_in(template: str, values: dict) -> str:
    # In one go, so that a name such as "{server}" stays what it is.
    return re.sub(r"\{(mention|name|username|server|count)\}", lambda found: values[found[1]], template)


def fill(template: str, member) -> str:
    values = {
        "mention": member.mention,
        "name": plain(member.display_name),
        "username": plain(member.name),
        "server": member.guild.name,
        "count": str(member.guild.member_count),
    }
    return fill_in(template, values).strip()[:MAX_LENGTH]


def parse_color(text: str) -> int | None:
    found = re.fullmatch(r"#?([0-9a-fA-F]{6})", text.strip())
    return int(found[1], 16) if found else None


def usable_image(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and bool(parts.hostname) and not re.search(r"\s", url) and len(url) <= 2048
    except ValueError:
        return False


def compose(template: str, member, *, card: bool, color: str, image: str = "", ping: bool = False) -> dict:
    """The arguments for send()."""
    text = fill(template, member)
    mentions = discord.AllowedMentions(
        everyone=False, roles=False, replied_user=False, users=[member] if ping else False
    )
    if not card:
        return {"content": text, "allowed_mentions": mentions}
    parsed = parse_color(color)
    embed = discord.Embed(description=text, color=DEFAULT_COLOR if parsed is None else parsed)
    embed.set_thumbnail(url=member.display_avatar.url)
    if usable_image(image):
        embed.set_image(url=image)
    # Mentions inside a card do not notify, so the member is named above it too.
    content = member.mention if ping and "{mention}" in template else None
    return {"content": content, "embed": embed, "allowed_mentions": mentions}
