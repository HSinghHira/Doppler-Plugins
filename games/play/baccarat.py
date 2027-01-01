"""Baccarat in Discord."""

import asyncio

from .. import scenes
from ..errors import GameError
from ..rules import baccarat, cards
from ..screen import Menu, Screen
from .table import Table


class BaccaratTable(Table):
    game = "baccarat"
    side = ""
    multiplied = False
    round: baccarat.Baccarat | None = None

    def options(self):
        pays = {"player": "Pays 1:1", "banker": "Pays 0.95:1, and wins a little more often", "tie": "Pays 9:1"}
        if self.free:
            pays = {"player": "Wins a little less often", "banker": "Wins a little more often", "tie": "Rare"}
        return [Menu("side", "Who wins?", tuple((key, name, pays[key]) for key, name in baccarat.SIDES.items()),
                     self.side)]

    async def choose(self, action, value):
        if value not in baccarat.SIDES:
            raise GameError("Choose the player, the banker or a tie.")
        self.side = value

    def ready(self):
        return bool(self.side)

    def play_label(self):
        return "Deal" if self.side else "Choose a side first"

    async def begin(self, interaction):
        self.round = baccarat.Baccarat(self.rng, self.side)
        await self.settle(self.round.worth, f"{self._name(self.side).capitalize()} was chosen, and {self._score()}")
        await self.reveal(interaction, lambda: scenes.baccarat_movie(self.round), "The cards are dealt")

    @staticmethod
    def _name(side: str) -> str:
        return "a tie" if side == "tie" else f"the {side}"

    def _score(self) -> str:
        ours, theirs = baccarat.points(self.round.player), baccarat.points(self.round.banker)
        if self.round.winner == "tie":
            return f"it is a tie with {ours} each"
        return f"{self._name(self.round.winner)} wins with {max(ours, theirs)} to {min(ours, theirs)}"

    async def result(self):
        score, game = self._score(), self.round
        chosen = "The choice was" if self.free else "The bet was on"
        hands = " ".join(map(cards.name, game.player)) + " against " + " ".join(map(cards.name, game.banker))
        return Screen(
            self.game,
            f"{score[0].upper()}{score[1:]}. {chosen} {self._name(self.side)}.\n{await self.verdict()}",
            await asyncio.to_thread(scenes.baccarat, game, self.side, self.tone()), below=await self.have(),
            alt=f"Player {hands} banker: {score}")
