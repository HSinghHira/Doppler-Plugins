"""What a reposted message looks like."""

import discord

from .emojis import DEFAULT, emoji_key

NO_MENTIONS = discord.AllowedMentions.none()
MAX_TEXT, MAX_EXCERPT, MAX_PICTURES, MAX_FILES = 3000, 200, 4, 5
# How many times the needed stars, with the emoji (when it is a star) and the colour.
STEPS = ((4, "💫", 0xFF9500), (2, "🌟", 0xFFB81C), (0, "⭐", 0xFFD966))


def plain(name: str) -> str:
    """A name that cannot format text or turn into a link."""
    # Brackets are set aside first, because the library escapes only some of them.
    name = " ".join(name.split()).translate({ord("["): "\ue000", ord("]"): "\ue001"})
    name = discord.utils.escape_markdown(name, ignore_links=False).replace("/", "/\u200b")
    return name.replace("\ue000", "\\[").replace("\ue001", "\\]")


def _step(stars: int, threshold: int):
    return next(step for step in STEPS if stars >= step[0] * threshold)


def header(stars: int, emoji: str, threshold: int, channel_id: int) -> str:
    if emoji_key(emoji) == DEFAULT:
        emoji = _step(stars, threshold)[1]
    return f"{emoji} **{stars:,}** · <#{channel_id}>"


def _inside(message):
    """Where the content is. That of a forwarded message is in a copy."""
    copies = getattr(message, "message_snapshots", None)
    return copies[0] if copies and not message.content else message


def _is_picture(file) -> bool:
    return (file.content_type or "").startswith("image/") and not file.is_spoiler()


def _pictures(content) -> list[str]:
    found = [file.url for file in content.attachments if _is_picture(file)]
    for embed in content.embeds:
        if embed.type in ("image", "gifv"):
            found.append(embed.thumbnail.url or embed.image.url)
        elif embed.type == "rich":
            found.append(embed.image.url)
    found += [sticker.url for sticker in content.stickers if sticker.format is not discord.StickerFormatType.lottie]
    return list(dict.fromkeys(url for url in found if url))[:MAX_PICTURES]


def _rich(content) -> str:
    """The text of a bot's embed, for messages that have nothing else."""
    for embed in content.embeds:
        if embed.type == "rich" and (embed.title or embed.description):
            return "\n".join(filter(None, (embed.title and f"**{embed.title}**", embed.description)))
    return ""


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _context(message) -> str | None:
    """One line on what the message refers to. Never what was said there: that is not this author's to share."""
    if _inside(message) is not message:
        return "-# ↪️ Forwarded"
    if message.type is not discord.MessageType.reply or message.reference is None:
        return None
    author = getattr(message.reference.resolved, "author", None)
    name = plain(author.display_name) if author else "a message"
    return f"-# ↩️ Reply to [{name}]({message.reference.jump_url})"


def embeds(message, stars: int, threshold: int) -> list[discord.Embed]:
    content = _inside(message)
    poll = getattr(message, "poll", None)
    parts = [
        _context(message),
        _shorten(content.content or _rich(content), MAX_TEXT),
        f"📊 **{discord.utils.escape_markdown(poll.question)}**" if poll else None,
    ]
    files = [file for file in content.attachments if not _is_picture(file)]
    parts += [
        f"📎 [{plain(_shorten(file.filename.removeprefix('SPOILER_'), 80))}]({file.url})"
        + (" (spoiler)" if file.is_spoiler() else "") for file in files[:MAX_FILES]
    ]
    # Discord shows the pictures of several embeds together when they have the same address.
    main = discord.Embed(
        description="\n".join(part for part in parts if part) or None, url=message.jump_url,
        colour=_step(stars, threshold)[2], timestamp=message.created_at,
    )
    main.set_author(name=_shorten(message.author.display_name, 256), icon_url=message.author.display_avatar.url)
    first, *others = _pictures(content) or [None]
    if first:
        main.set_image(url=first)
    return [main, *(discord.Embed(url=message.jump_url).set_image(url=url) for url in others)]


def excerpt(message) -> str:
    """A line that reminds people of the message, for lists."""
    content = _inside(message)
    poll = getattr(message, "poll", None)
    text = message.clean_content if content is message else content.content
    text = text or (poll.question if poll else "") or _rich(content)
    if not text.strip():
        files = [file.filename.removeprefix("SPOILER_") for file in content.attachments]
        text = f"📎 {', '.join(files)}" if files else "Sticker" if content.stickers else "No text"
    return _shorten(" ".join(text.split()), MAX_EXCERPT)


def link(url: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="Go to message", url=url))
    view.stop()  # Nothing to wait for: Discord opens the link itself.
    return view


def same(message, content: str, wanted: list[discord.Embed]) -> bool:
    """Whether a message already looks like this, so that it does not have to be edited."""
    now = message.embeds
    return message.content == content and len(now) == len(wanted) and all(
        (old.description or "") == (new.description or "") and old.author.name == new.author.name
        and bool(old.image.url) == bool(new.image.url)
        for old, new in zip(now, wanted, strict=True)
    )
