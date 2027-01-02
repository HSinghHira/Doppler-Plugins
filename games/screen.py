"""The messages that make up the games: a card with a picture, text, and buttons and menus below.

Buttons carry the ID of their game, and the cog hands every press to the service. So they need nothing from
discord.py's own list of buttons, and a game that is over can say so, also after a restart.
"""

import io
from dataclasses import dataclass, field

import discord
from discord import ui

from .catalog import GAMES

PREFIX = "games:"
NOBODY = discord.AllowedMentions.none()
COLOURS = {
    "blackjack": 0x10B981, "slots": 0xF43F8E, "roulette": 0xF43F5E, "crash": 0x6366F1, "mines": 0xA3C93A,
    "plinko": 0x22D3EE, "higherlower": 0xFBBF24, "rps": 0xFB7185, "connect4": 0x3B82F6, "trivia": 0xA78BFA,
    "baccarat": 0xD97706, "videopoker": 0x2563EB, "tower": 0xF97316, "keno": 0x8B5CF6, "scratch": 0xEAB308,
    "lottery": 0xEC4899, "horserace": 0x84CC16, "colourclash": 0xF97316, "battleship": 0x0EA5E9, "wordguess": 0x22C55E,
    "flags": 0x38BDF8,
    "counting": 0xD946EF, "poker": 0x059669, "tictactoe": 0x14B8A6, "hangman": 0x64748B, "lobby": 0x6366F1,
}
GREEN, GREY, RED, BLUE = (discord.ButtonStyle.success, discord.ButtonStyle.secondary, discord.ButtonStyle.danger,
                          discord.ButtonStyle.primary)


@dataclass(frozen=True)
class Button:
    action: str
    label: str | None
    style: discord.ButtonStyle = GREY
    emoji: str | None = None
    off: bool = False


@dataclass(frozen=True)
class Menu:
    action: str
    hint: str
    options: tuple[tuple[str, str, str], ...]   # Value, label and description.
    chosen: str = ""
    off: bool = False


@dataclass(frozen=True)
class People:
    """A menu with the members of the server."""

    action: str
    hint: str


@dataclass
class Screen:
    game: str
    text: str
    picture: bytes | None = None
    rows: list = field(default_factory=list)    # Lists of buttons, or a menu.
    below: str = ""                             # Small text at the end.
    alt: str = ""                               # What the picture shows, for members who cannot see it.
    titled: bool = True                         # Whether the name of the game is above the text.

    def file(self) -> discord.File | None:
        if self.picture is None:
            return None
        ending = "gif" if self.picture[:3] == b"GIF" else "png"
        return discord.File(io.BytesIO(self.picture), f"{self.game}.{ending}", description=self.alt[:1000] or None)

    def view(self, key: str, logos: dict[str, str]) -> tuple[ui.LayoutView, discord.File | None]:
        file = self.file()
        box = ui.Container(accent_colour=COLOURS[self.game])
        if file:
            box.add_item(ui.MediaGallery(discord.MediaGalleryItem(file, description=self.alt[:1000] or None)))
        name = GAMES[self.game].name if self.game in GAMES else "Games"
        title = f"### {logo(self.game, logos)} {name}\n" if self.titled else ""
        if words := title + self.text:
            box.add_item(ui.TextDisplay(words[:3500]))
        for row in self.rows:
            if row:
                box.add_item(_row(row, f"{PREFIX}{key}:"))
        if self.below:
            box.add_item(ui.TextDisplay(f"-# {self.below}"[:400]))
        view = ui.LayoutView(timeout=None)
        view.add_item(box)
        view.stop()     # The cog answers the buttons, so discord.py need not remember them.
        return view, file


def logo(game: str, logos: dict[str, str]) -> str:
    return logos.get(game) or (GAMES[game].emoji if game in GAMES else "🎮")


def _row(row, prefix: str) -> ui.ActionRow:
    line = ui.ActionRow()
    if isinstance(row, Menu):
        line.add_item(ui.Select(
            custom_id=prefix + row.action, placeholder=row.hint, disabled=row.off,
            options=[discord.SelectOption(value=value, label=label[:100], description=about[:100] or None,
                                          default=value == row.chosen) for value, label, about in row.options[:25]],
        ))
        return line
    if isinstance(row, People):
        line.add_item(ui.UserSelect(custom_id=prefix + row.action, placeholder=row.hint))
        return line
    for button in row:
        line.add_item(ui.Button(custom_id=prefix + button.action, label=button.label and button.label[:80],
                                style=button.style, emoji=button.emoji, disabled=button.off))
    return line


async def reply(interaction: discord.Interaction, content: str | None = None, **options):
    """Answer only whoever pressed, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=NOBODY, **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class Form(ui.Modal):
    """One question. What was typed goes to `done`, together with the interaction."""

    def __init__(self, service, title: str, label: str, done, *, value: str = "", hint: str = "", most: int = 100):
        super().__init__(title=title[:45], timeout=300)
        self.service, self.done = service, done
        self.field = ui.TextInput(default=value or None, placeholder=hint[:100] or None, max_length=most)
        self.add_item(ui.Label(text=label[:45], component=self.field))
        service.forms.add(self)

    def stop(self):
        self.service.forms.discard(self)
        super().stop()

    async def on_timeout(self):
        self.service.forms.discard(self)

    async def on_submit(self, interaction: discord.Interaction):
        self.service.forms.discard(self)
        await self.service.answer(interaction, self.done(interaction, self.field.value))
