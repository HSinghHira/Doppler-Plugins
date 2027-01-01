"""Writing amounts and names. What the currency is called is set in Doppler, for all plugins."""

import re
from dataclasses import dataclass

import discord

_SERVER_EMOJI = re.compile(r"<a?:\w+:\d+>")


@dataclass(frozen=True)
class Currency:
    symbol: str
    name: str

    def plain(self, amount: int) -> str:
        """For menus and the page, where Discord does not draw the server's own emoji."""
        name = "coin" if abs(amount) == 1 and self.name == "coins" else self.name
        return f"{amount:,} {name}"

    def text(self, amount: int) -> str:
        """For messages."""
        number, _, name = self.plain(amount).partition(" ")
        return f"{self.symbol} **{number}** {name}".strip()

    def describe(self) -> dict:
        return {"name": self.name, "symbol": "" if _SERVER_EMOJI.fullmatch(self.symbol) else self.symbol}


def plain(name: str) -> str:
    """A name that cannot format text, notify anybody or turn into a link."""
    text = discord.utils.escape_mentions(discord.utils.escape_markdown(" ".join(name.split()), ignore_links=False))
    return text.replace("/", "/\u200b")


def count(number: int, word: str) -> str:
    return f"{number:,} {word}" if number == 1 else f"{number:,} {word}s"
