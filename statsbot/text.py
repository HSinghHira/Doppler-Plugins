"""Numbers and names as people read them."""

import discord


def plain(text: str) -> str:
    """A name chosen by a stranger, without formatting, mentions or links."""
    text = " ".join(text.split())[:60].replace("://", ":/​/").replace("@", "@​").replace("<", "‹")
    return discord.utils.escape_markdown(text)


def count(number: int, word: str) -> str:
    return f"{number:,} {word}{'' if number == 1 else 's'}"


def duration(seconds: int) -> str:
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"{hours:,} h" if not rest or hours >= 100 else f"{hours} h {rest} min"


def amount(kind: str, number: int) -> str:
    return duration(number) if kind == "voice" else count(number, "message")


def change(now: int, before: int | None) -> str:
    """Compared with the period before, or nothing when there is nothing to compare with."""
    if not before:
        return ""
    percent = round((now - before) * 100 / before)
    return f"{percent:+,}%" if percent else "±0%"
