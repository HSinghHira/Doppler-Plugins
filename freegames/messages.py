"""The daily message: one box with the date, and the games of every store under its logo.

It is made of Discord's layout components, because an embed cannot have lines between its parts.
"""

from datetime import date

import discord
from discord import ui

from .sources import Game
from .stores import STORES

MAX_TEXT = 3900   # Discord allows 4,000 characters in all parts together. The rest is for the mentioned role.
COLOUR = 0x4F46E5
CREDIT = "-# Some of these were found by [GamerPower](https://www.gamerpower.com)"


def plain(text: str) -> str:
    """Text from a stranger that cannot format anything, notify anybody or end the link it is in."""
    text = discord.utils.escape_markdown(" ".join(text.split()), ignore_links=False)
    text = discord.utils.escape_mentions(text).replace("://", ":/\u200b/")
    return text.replace("[", "\\[").replace("]", "\\]")


def number(value: int) -> str:
    """A number in emojis, such as 1️⃣2️⃣."""
    return "🔟" if value == 10 else "".join(f"{digit}\ufe0f\u20e3" for digit in str(value))


def line(game: Game, place: int) -> str:
    title = game.title if len(game.title) <= 80 else f"{game.title[:79]}…"
    parts = [f"{number(place)} **[{plain(title)}]({game.url})**"]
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


def describe(groups: dict[str, list[Game]], logos: dict[str, str], most: int, room: int) -> list[str]:
    """The text of each store, with as many games as fit. Every store gets its first game before any gets its second."""
    heads = {store: f"### {logos.get(store, '')} {STORES[store].name}".replace("  ", " ") for store in groups}
    shown = {store: [] for store in groups}
    # Room for each heading and for "and 123 more", with line breaks.
    left = room - sum(len(head) + 20 for head in heads.values())
    full = set()
    for index in range(most):
        for store, games in groups.items():
            if index >= len(games) or store in full:
                continue
            entry = line(games[index], index + 1)
            if len(entry) + 1 > left:
                full.add(store)
                continue
            shown[store].append(entry)
            left -= len(entry) + 1
    texts = []
    for store, games in groups.items():
        hidden = len(games) - len(shown[store])
        texts.append("\n".join([heads[store], *shown[store], *([f"-# and {hidden} more"] if hidden else [])]))
    return texts


def compose(games: list[Game], new: set[str], logos: dict[str, str], *, today: date, most: int, picture: bool,
            credit: bool, role: discord.Role | None = None) -> ui.LayoutView:
    groups = grouped(games, new)
    title = f"# {today:%A}, {today.day} {today:%B %Y}"
    stores = f"{len(groups)} stores" if len(groups) != 1 else "1 store"
    offers = f"{len(games)} offers" if len(games) != 1 else "1 offer"
    end = f"-# {offers} in {stores}" + (f"\n{CREDIT}" if credit else "")
    box = ui.Container(ui.TextDisplay(title), accent_colour=COLOUR)
    for text in describe(groups, logos, most, MAX_TEXT - len(title) - len(end)):
        box.add_item(ui.Separator()).add_item(ui.TextDisplay(text))
    box.add_item(ui.Separator())
    # The most interesting one: new, a whole game, and worth the most.
    pictures = sorted(
        (game for game in games if game.image), key=lambda game: (game.extra, game.id not in new, -game.price)
    )
    if picture and pictures:
        box.add_item(ui.MediaGallery(discord.MediaGalleryItem(pictures[0].image)))
    box.add_item(ui.TextDisplay(end))
    view = ui.LayoutView(timeout=None)
    if role:
        view.add_item(ui.TextDisplay(role.mention))
    view.add_item(box)
    view.stop()   # Nothing in it can be pressed, so discord.py need not listen.
    return view
