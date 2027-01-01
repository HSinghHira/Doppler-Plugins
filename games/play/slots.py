"""Slots in Discord."""

import asyncio

from .. import pictures
from ..rules import slots
from ..screen import Screen
from .table import Table


class SlotsTable(Table):
    game = "slots"
    reels = ()
    wins = ()

    async def begin(self, interaction):
        self.reels = slots.spin(self.rng)
        self.wins = slots.wins(self.reels)
        names = ", ".join(slots.SYMBOLS[symbol].name for _, symbol, _ in self.wins)
        await self.settle(sum(pays for _, _, pays in self.wins), f"Lines: {names}" if names else "No line")
        await self.reveal(interaction, lambda: pictures.machine_movie(self.reels), "The reels are spinning")

    def play_label(self):
        return "Spin"

    async def result(self):
        lines = [f"3 × {slots.SYMBOLS[symbol].name}: {pictures.times(pays)}" for _, symbol, pays in self.wins]
        text = "\n".join([await self.verdict(), *lines])
        rows = ", ".join(" ".join(slots.SYMBOLS[reel[row]].name for reel in self.reels) for row in range(3))
        picture = await asyncio.to_thread(pictures.machine, self.reels, tuple(line for line, _, _ in self.wins))
        return Screen(self.game, text, picture, below=await self.have(), alt=f"The reels show: {rows}")
