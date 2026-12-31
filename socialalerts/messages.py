"""Turning a post into a Discord message."""

import re
from datetime import UTC, datetime

import discord

from .feeds import Item, web_url

MAX_LENGTH = 2000
MENTIONS = ("none", "everyone", "here")


def plain(text: str) -> str:
    """Text from a stranger that cannot format anything, notify anybody or turn into a link."""
    text = discord.utils.escape_markdown(" ".join(text.split()), ignore_links=False)
    return discord.utils.escape_mentions(text).replace("://", ":/\u200b/")


def fill(template: str, name: str, item: Item, card: bool) -> str:
    url = web_url(item.url)
    # A card replaces Discord's own preview of the link, which <> turns off.
    values = {
        "name": plain(name), "title": plain(item.title), "game": plain(item.game) or "something",
        "url": f"<{url}>" if card and url else url,
    }
    # In one go, so that a title such as "{url}" stays what it is.
    text = re.sub(r"\{(name|title|game|url)\}", lambda found: values[found[1]], template).strip()
    if not card and "{url}" not in template:
        text = f"{text}\n{url}".strip()
    return text


def compose(alert: dict, item: Item, platform, *, notify: bool = True) -> dict:
    """The arguments for send()."""
    card = alert["style"] == "card"
    text = fill(alert["text"], alert["name"], item, card)
    mention = alert["mention"] if notify else "none"
    allowed = discord.AllowedMentions.none()
    if mention in ("everyone", "here"):
        text, allowed.everyone = f"@{mention} {text}", True
    elif mention != "none":
        text, allowed.roles = f"<@&{mention}> {text}", [discord.Object(int(mention))]
    message = {"content": text[:MAX_LENGTH] or None, "allowed_mentions": allowed}
    if not card:
        return message
    embed = discord.Embed(
        title=plain(item.title)[:256], url=web_url(item.url) or None, color=platform.colour,
        description=plain(item.text)[:1000] if item.text and item.text != item.title else None,
    )
    embed.set_author(
        name=alert["name"][:256], url=web_url(alert["url"]) or None, icon_url=web_url(alert["image"]) or None
    )
    if item.game:
        embed.add_field(name="Playing", value=plain(item.game)[:1000])
    if image := web_url(item.image):
        embed.set_image(url=image)
    embed.set_footer(text=platform.name)
    if item.published:
        embed.timestamp = datetime.fromtimestamp(item.published, UTC)
    return {**message, "embed": embed}
