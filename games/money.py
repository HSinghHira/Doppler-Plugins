"""Reading and writing amounts. What the currency is called is set in Doppler, for all plugins."""

import re
from dataclasses import dataclass

import discord

from .errors import GameError

_SERVER_EMOJI = re.compile(r"<a?:\w+:\d+>")
_AMOUNT = re.compile(r"(\d{1,12})(?:\.(\d{1,3}))?(k|m)?")
_SEPARATED = re.compile(r"\d{1,3}(?:[,' ]\d{3})+")


@dataclass(frozen=True)
class Currency:
    symbol: str
    name: str

    def plain(self, amount: int) -> str:
        """For buttons, pictures and the page, where Discord does not draw the server's own emoji."""
        name = "coin" if abs(amount) == 1 and self.name == "coins" else self.name
        return f"{amount:,} {name}"

    def text(self, amount: int) -> str:
        """For messages."""
        number, _, name = self.plain(amount).partition(" ")
        return f"{self.symbol} **{number}** {name}".strip()

    def describe(self) -> dict:
        return {"name": self.name, "symbol": "" if _SERVER_EMOJI.fullmatch(self.symbol) else self.symbol}


def short(amount: int) -> str:
    """For chips, such as 950, 1.5k or 20M."""
    for size, letter in ((1_000_000, "M"), (1_000, "k")):
        if amount >= size:
            return f"{amount // (size // 10) / 10:g}{letter}"
    return str(amount)


def chips(count: int) -> str:
    return f"{count:,} chip{'s' * (count != 1)}"


def amount(words: str, balance: int, highest: int) -> int:
    """What somebody typed as a bet: 250, 1,000, 2.5k, half or all."""
    words = words.strip().casefold()
    if words in ("all", "max", "everything"):
        return min(balance, highest)
    if words == "half":
        return min(balance // 2, highest)
    if _SEPARATED.fullmatch(words):
        words = re.sub(r"\D", "", words)
    if not (found := _AMOUNT.fullmatch(words)):
        raise GameError("Write the bet as a number, such as 250 or 2.5k, or as half or all.")
    whole, part, letter = found.groups()
    thousandths = int(whole) * 1000 + int((part or "0").ljust(3, "0"))
    value = thousandths * {None: 1, "k": 1_000, "m": 1_000_000}[letter]
    if value % 1000:
        raise GameError("A bet has to be a whole number.")
    return value // 1000


def plain(name: str) -> str:
    """A name that cannot format text, notify anybody or turn into a link."""
    text = discord.utils.escape_mentions(discord.utils.escape_markdown(" ".join(name.split()), ignore_links=False))
    return text.replace("/", "/\u200b")
