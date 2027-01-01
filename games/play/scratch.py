"""Scratch Cards in Discord, with a button for each field."""

import asyncio

from .. import scenes
from ..errors import GameError
from ..rules import scratch
from ..screen import BLUE, GREEN, GREY, Button, Screen
from .table import Table

EMOJIS = {"star": "⭐", "seven": "7️⃣", "gem": "💎", "bell": "🔔", "clover": "🍀", "lemon": "🍋", "cherry": "🍒"}


class ScratchTable(Table):
    game = "scratch"
    card: scratch.Card | None = None

    def play_label(self):
        return "Take a card" if self.free else "Buy a card"

    async def begin(self, interaction):
        self.card = scratch.Card(self.rng)
        await self.show(interaction)

    async def move(self, interaction, action, value):
        card = self.card
        if action == "all":
            card.open = set(range(scratch.FIELDS))
        else:
            place = int(action[1:]) if action[:1] == "f" and action[1:].isdigit() else -1
            if not 0 <= place < scratch.FIELDS or place in card.open:
                raise GameError("That field is scratched already.")
            card.open.add(place)
        if not card.done:
            return await self.show(interaction)
        await self._end()
        return await self.finish(interaction)

    async def _end(self):
        name = self.card.prize
        await self.settle(self.card.worth, f"Three times {EMOJIS[name]}" if name else "No three of a kind")

    async def leave(self):
        """What is on the card counts, whether or not it was scratched."""
        await self._end()

    def _alt(self, over: bool) -> str:
        names = [name if over or place in self.card.open else "covered" for place, name in enumerate(self.card.fields)]
        return "A card with " + ", ".join(names)

    async def playing(self):
        currency, card = await self.service.currency(), self.card
        fields = [Button(f"f{place}", None, GREY if place in card.open else BLUE,
                         EMOJIS[name] if place in card.open else "🪙", off=place in card.open)
                  for place, name in enumerate(card.fields)]
        rows = [*(fields[at:at + 3] for at in (0, 3, 6)), [Button("all", "Scratch everything", GREEN, "✨")]]
        return Screen(self.game, self.head(currency, "The card cost"),
                      await asyncio.to_thread(scenes.scratch, card, False), rows, alt=self._alt(False))

    async def result(self):
        name = self.card.prize
        head = f"Three times {EMOJIS[name]}!" if name else "No three of a kind this time."
        return Screen(self.game, f"{head}\n{await self.verdict()}",
                      await asyncio.to_thread(scenes.scratch, self.card, True), below=await self.have(),
                      alt=self._alt(True))
