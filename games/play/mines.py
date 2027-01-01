"""Mines in Discord, with a button for each of the 25 tiles."""

import asyncio

from .. import pictures
from ..canvas import GOLD, GREEN, RED, WHITE
from ..errors import GameError
from ..rules import mines
from ..screen import BLUE, GREY, Button, Menu, Screen
from ..screen import GREEN as OUT
from ..screen import RED as BOOM
from .table import Table


class MinesTable(Table):
    game = "mines"
    bombs = 3
    round: mines.Mines | None = None

    def options(self):
        return [Menu("bombs", "How many bombs?", tuple(
            (str(count), f"{count} bomb{'s' * (count > 1)}",
             f"The first gem makes {pictures.times(self._first(count))}")
            for count in mines.BOMBS), str(self.bombs))]

    def _first(self, count: int) -> int:
        return mines.multiplier(count, 1, self.service.edge)

    async def choose(self, action, value):
        if value in map(str, mines.BOMBS):
            self.bombs = int(value)

    async def begin(self, interaction):
        self.round = mines.Mines(self.rng, self.bombs, self.service.edge)
        await self.show(interaction)

    async def move(self, interaction, action, value):
        game = self.round
        if action == "out":
            if not game.opened:
                raise GameError("Open at least one tile first.")
            return await self._out(interaction)
        tile = game.pick() if action == "any" else int(action[1:]) if action[:1] == "t" and action[1:].isdigit() else -1
        if not 0 <= tile < mines.TILES or tile in game.opened:
            raise GameError("That tile is open already.")
        limit = (await self.service.config()).win_max
        if not game.open(tile):
            await self.settle(0, f"Hit a bomb after {len(game.opened)} gems, with {game.bombs} bombs")
            return await self.finish(interaction)
        if game.cleared or limit and self.bet.stake * game.worth // 100 >= limit:
            return await self._out(interaction)     # More is not possible.
        return await self.show(interaction)

    async def _out(self, interaction):
        game = self.round
        gems = len(game.opened)
        await self.settle(game.worth, f"{pictures.times(game.worth)} after {gems} gem{'s' * (gems != 1)}, with "
                          f"{game.bombs} bomb{'s' * (game.bombs != 1)}")
        await self.finish(interaction)

    async def leave(self):
        if not self.round.opened:
            return await super().leave()
        return await self.settle(self.round.worth, "Nobody played on, so it was cashed out")

    async def _picture(self, over: bool):
        game, stake = self.round, self.bet.stake
        closed = 25 - len(game.opened)
        facts = [("Bombs", str(game.bombs), WHITE)]
        if over:
            facts += [("Gems", str(len(game.opened)), WHITE),
                      ("You get", f"{self.paid:,}", GREEN if self.paid else RED)]
        else:
            facts += [("Worth now", self.worth(game.worth, stake), GREEN if game.opened else WHITE),
                      ("With the next gem", self.worth(game.next, stake), GOLD),
                      ("Chance for a gem", f"{100 * (closed - game.bombs) // closed}%", WHITE)]
        return await asyncio.to_thread(pictures.mines, game, over, facts)

    def _tiles(self) -> list[list[Button]]:
        game, rows = self.round, []
        for row in range(5):
            line = []
            for tile in range(row * 5, row * 5 + 5):
                opened = tile in game.opened
                line.append(Button(f"t{tile}", None, BLUE if opened else GREY, "💎" if opened else "▪️", off=opened))
            rows.append(line)
        return rows

    async def playing(self):
        currency, game = await self.service.currency(), self.round
        now = self.bet.stake * game.worth // 100
        rows = [*self._tiles(), [
            Button("out", f"Cash out {currency.plain(now)}", OUT, "💰", off=not game.opened),
            Button("any", "Any tile", BOOM, "🎲"),
        ]]
        return Screen(self.game, f"{self.who()} · Bet: {currency.text(self.bet.stake)}", await self._picture(False),
                      rows,
                      alt=f"{len(game.opened)} gems found, worth {pictures.times(game.worth)}")

    async def result(self):
        text = await self.verdict()
        if self.round.hit is not None:
            text = f"💥 Boom! {text}"
        return Screen(self.game, text, await self._picture(True), below=await self.have(), alt=self.detail)
