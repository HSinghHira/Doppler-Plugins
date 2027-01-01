"""Tower in Discord, with a button for each door of the next floor."""

import asyncio

from .. import pictures, scenes
from ..canvas import GOLD, GREEN, RED, WHITE
from ..errors import GameError
from ..rules import tower
from ..screen import BLUE, GREY, Button, Menu, Screen
from ..screen import GREEN as OUT
from .table import Table


class TowerTable(Table):
    game = "tower"
    level = "medium"
    round: tower.Tower | None = None

    def options(self):
        return [Menu("level", "How risky?", tuple(
            (key, name, f"{doors} doors, {traps} trap{'s' * (traps > 1)}. The top "
                        f"{'is' if self.free else 'pays'} "
                        f"{pictures.times(tower.multiplier(key, tower.FLOORS, self.service.edge))}")
            for key, (name, doors, traps) in tower.LEVELS.items()), self.level)]

    async def choose(self, action, value):
        if value in tower.LEVELS:
            self.level = value

    def play_label(self):
        return "Climb"

    async def begin(self, interaction):
        self.round = tower.Tower(self.rng, self.level, self.service.edge)
        await self.show(interaction)

    async def move(self, interaction, action, value):
        game = self.round
        if action == "out":
            if not game.climbed:
                raise GameError("Climb at least one floor first.")
            return await self._out(interaction)
        door = self.rng.randrange(game.doors) if action == "any" else \
            int(action[1:]) if action[:1] == "d" and action[1:].isdigit() else -1
        if not 0 <= door < game.doors:
            raise GameError("There is no such door.")
        if not game.enter(door):
            await self.settle(0, f"Fell from floor {len(game.way)}, {tower.LEVELS[game.level][0].lower()}")
            return await self.finish(interaction)
        limit = await self.most()
        if game.on_top or limit and self.bet.stake * game.worth // 100 >= limit:
            return await self._out(interaction)     # More is not possible.
        return await self.show(interaction)

    async def _out(self, interaction):
        game = self.round
        await self.settle(game.worth, f"{pictures.times(game.worth)} on floor {game.climbed}, "
                                      f"{tower.LEVELS[game.level][0].lower()}")
        await self.finish(interaction)

    async def leave(self):
        if not self.round.climbed:
            return await super().leave()
        return await self.settle(self.round.worth, "Nobody played on, so it was cashed out")

    async def _picture(self, over: bool):
        game, stake = self.round, self.bet.stake
        name, doors, traps = tower.LEVELS[game.level]
        facts = [("Level", name, WHITE)]
        if over:
            facts += [("Floors", f"{game.climbed} of {tower.FLOORS}", WHITE),
                      ("Result" if self.free else "You get", self.amount(self.paid), GREEN if self.paid else RED)]
        else:
            facts += [("Worth now", self.worth(game.worth, stake), GREEN if game.climbed else WHITE),
                      ("With the next floor", self.worth(game.next, stake), GOLD),
                      ("Chance to get there", f"{100 * (doors - traps) // doors}%", WHITE)]
        return await asyncio.to_thread(scenes.tower, game, over, facts)

    async def playing(self):
        currency, game = await self.service.currency(), self.round
        now = self.out(currency, self.bet.stake * game.worth // 100)
        rows = [[Button(f"d{door}", f"Door {door + 1}", BLUE, "🚪") for door in range(game.doors)],
                [Button("out", now, OUT, self.stop, off=not game.climbed),
                 Button("any", "Any door", GREY, "🎲")]]
        return Screen(
            self.game, f"{self.head(currency)}\n"
                       f"Which door on floor {game.climbed + 1}?",
            await self._picture(False), rows, alt=f"{game.climbed} floors climbed, worth {pictures.times(game.worth)}")

    async def result(self):
        text = await self.verdict()
        if self.round.fallen:
            text = f"💥 That door was a trap! {text}"
        elif self.round.on_top:
            text = f"🚩 All the way up! {text}"
        return Screen(self.game, text, await self._picture(True), below=await self.have(), alt=self.detail)
