"""Plinko in Discord."""

import asyncio

from .. import pictures
from ..canvas import GOLD, GREEN, RED, WHITE
from ..rules import plinko
from ..screen import Menu, Screen
from .table import Table


class PlinkoTable(Table):
    game = "plinko"
    risk = "medium"
    way = ()
    times = 0

    def options(self):
        return [Menu("risk", "How much risk?", tuple(
            (key, name, f"From {pictures.times(min(plinko.TABLES[key]))} in the middle to "
                        f"{pictures.times(plinko.TABLES[key][0])} at the edges") for key, name in plinko.RISKS.items()
        ), self.risk)]

    async def choose(self, action, value):
        if value in plinko.RISKS:
            self.risk = value

    def play_label(self):
        return "Drop the ball"

    def cover(self):
        return pictures.board(self.risk, None, [
            *([] if self.free else [("Bet", f"{self.stake:,}", WHITE)]),
            ("Risk", plinko.RISKS[self.risk].split()[0], WHITE)])

    async def begin(self, interaction):
        self.way = plinko.drop(self.rng)
        self.times = plinko.slots(self.risk)[sum(self.way)]
        await self.settle(self.times, f"{pictures.times(self.times)} with {plinko.RISKS[self.risk].lower()}")
        await self.reveal(interaction, lambda: pictures.board_movie(self.risk, self.way), "The ball is falling")

    async def result(self):
        tone = {"won": GREEN, "push": GOLD, "lost": RED}[self.tone()]
        facts = [("Bet", f"{self.bet.stake:,}", WHITE), ("Risk", plinko.RISKS[self.risk].split()[0], WHITE),
                 ("Landed on", pictures.times(self.times), tone), ("You get", f"{self.paid:,}", tone)]
        if self.free:
            facts = facts[1:-1]
        picture = await asyncio.to_thread(pictures.board, self.risk, self.way, facts)
        return Screen(self.game, f"The ball landed on **{pictures.times(self.times)}**.\n{await self.verdict()}",
                      picture,
                      below=await self.have(), alt=f"The ball landed on {pictures.times(self.times)}")
