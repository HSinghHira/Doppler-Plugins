"""The daily message: one embed with the games of every store under its logo."""

from datetime import UTC, datetime

import discord

from .sources import Game
from .stores import STORES

MAX_DESCRIPTION = 4096
COLOUR = 0x4F46E5
CREDIT = "-# Some of these were found by [GamerPower](https://www.gamerpower.com)"


def plain(text: str) -> str:
    """Text from a stranger that cannot format anything, notify anybody or end the link it is in."""
    text = discord.utils.escape_markdown(" ".join(text.split()), ignore_links=False)
    text = discord.utils.escape_mentions(text).replace("://", ":/\u200b/")
    return text.replace("[", "\\[").replace("]", "\\]")


def line(game: Game, new: bool) -> str:
    title = game.title if len(game.title) <= 80 else f"{game.title[:79]}…"
    parts = [f"{'🆕 ' if new else ''}**[{plain(title)}]({game.url})**"]
    if game.worth:
        parts[0] += f" ~~{plain(game.worth)}~~"
    if game.where:
        parts.append(plain(game.where[:40]))
    if game.extra:
        parts.append("DLC or item")
    if game.key:
        parts.append("key, while they last")
    if game.ends:
        parts.append(f"ends <t:{game.ends}:R>")
    return " · ".join(parts)


def grouped(games: list[Game], new: set[str]) -> dict[str, list[Game]]:
    """Stores in their usual order. In each, new games first, then the most valuable."""
    groups = {store: [game for game in games if game.store == store] for store in STORES}
    for group in groups.values():
        group.sort(key=lambda game: (game.extra, game.id not in new, -game.price, game.title.casefold()))
    return {store: group for store, group in groups.items() if group}


def describe(groups: dict[str, list[Game]], new: set[str], logos: dict[str, str], most: int, credit: bool) -> str:
    """As many games as fit. Every store gets its first game before any gets its second."""
    heads = {store: f"### {logos.get(store, '')} {STORES[store].name}".replace("  ", " ") for store in groups}
    shown = {store: [] for store in groups}
    left = MAX_DESCRIPTION - len(CREDIT) - 2
    # Room for each heading and for "and 123 more", with line breaks.
    left -= sum(len(head) + 20 for head in heads.values())
    full = set()
    for index in range(most):
        for store, games in groups.items():
            if index >= len(games) or store in full:
                continue
            entry = line(games[index], games[index].id in new)
            if len(entry) + 1 > left:
                full.add(store)
                continue
            shown[store].append(entry)
            left -= len(entry) + 1
    lines = []
    for store, games in groups.items():
        hidden = len(games) - len(shown[store])
        lines += [heads[store], *shown[store]]
        if hidden:
            lines.append(f"-# and {hidden} more")
    if credit:
        lines.append(CREDIT)
    return "\n".join(lines)


def compose(games: list[Game], new: set[str], logos: dict[str, str], *, most: int, picture: bool,
            credit: bool) -> discord.Embed:
    groups = grouped(games, new)
    embed = discord.Embed(
        title="🎁 Free games today", color=COLOUR, timestamp=datetime.now(UTC),
        description=describe(groups, new, logos, most, credit),
    )
    stores = f"{len(groups)} stores" if len(groups) != 1 else "1 store"
    offers = f"{len(games)} offers" if len(games) != 1 else "1 offer"
    embed.set_footer(text=f"{offers} in {stores}")
    if picture:
        # The most interesting one: new, a whole game, and worth the most.
        candidates = sorted(
            (game for game in games if game.image), key=lambda game: (game.extra, game.id not in new, -game.price)
        )
        if candidates:
            embed.set_image(url=candidates[0].image)
    return embed
