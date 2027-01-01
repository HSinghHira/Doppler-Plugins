"""Turning a spec into the arguments for Discord's send()."""

import re
from datetime import datetime

import discord

from .timing import DAYS, long_date

PLACEHOLDERS = ("server", "members", "date", "weekday")


def fill(template: str, guild, now: datetime) -> str:
    values = {
        "server": guild.name, "members": f"{guild.member_count or 0:,}", "date": long_date(now.date()),
        "weekday": DAYS[now.weekday()],
    }
    # In one go, so that a server called "{date}" stays what it is.
    return re.sub(rf"\{{({'|'.join(PLACEHOLDERS)})\}}", lambda found: values[found[1]], template)


def compose(spec: dict, guild, now: datetime, *, notify: bool = True) -> dict:
    text = fill(spec["text"], guild, now)
    mention = spec["mention"] if notify else "none"
    # Only who was chosen is notified, whatever the text says.
    allowed, prefix = discord.AllowedMentions.none(), ""
    if mention in ("everyone", "here"):
        prefix, allowed.everyone = f"@{mention}", True
    elif mention != "none":
        prefix, allowed.roles = f"<@&{mention}>", [discord.Object(int(mention))]
    message = {"allowed_mentions": allowed}
    if spec["silent"]:
        message["silent"] = True
    if spec["style"] == "text":
        return {**message, "content": f"{prefix} {text}".strip()[:2000]}
    embed = discord.Embed(
        title=fill(spec["title"], guild, now)[:256] or None, description=text[:4096] or None,
        colour=int(spec["colour"][1:], 16),
    )
    if spec["image"]:
        embed.set_image(url=spec["image"])
    return {**message, "content": prefix or None, "embed": embed}
