"""Higher or Lower in Discord."""

import asyncio

from .. import pictures
from ..errors import GameError
from ..rules import cards
from ..rules.higherlower import HigherLower
from ..screen import GREEN, GREY, RED, Button, Screen
from .table import Table


class HigherLowerTable(Table):
    game = "higherlower"
    round: HigherLower | None = None
    note = ""

    async def begin(self, interaction):
        self.round, self.note = HigherLower(self.rng, self.service.edge), ""
        await self.show(interaction)

    async def move(self, interaction, action, value):
        game = self.round
        if action == "out":
            if not game.right:
                raise GameError("Guess at least one card first.")
            return await self._out(interaction)
        if action == "skip":
            if not game.skips:
                raise GameError("You have no skips left.")
            game.skip()
            self.note = "You skipped a card."
            return await self.show(interaction)
        if action not in ("higher", "lower") or not game.chances(action):
            raise GameError("That is not possible with this card.")
        outcome = game.guess(action)
        self.note = {"right": "✅ Right!", "same": "The same rank, so nothing changes.", "wrong": ""}[outcome]
        if game.lost:
            await self.settle(0, f"Wrong after {game.right} right guesses")
            return await self.finish(interaction)
        limit = await self.most()
        if game.finished or limit and self.bet.stake * game.worth // 100 >= limit:
            return await self._out(interaction)
        return await self.show(interaction)

    async def _out(self, interaction):
        right = self.round.right
        await self.settle(self.round.worth, f"{pictures.times(self.round.worth)} after {right} right "
                          f"guess{'es' * (right != 1)}")
        await self.finish(interaction)

    async def leave(self):
        if not self.round.right:
            return await super().leave()
        return await self.settle(self.round.worth, "Nobody played on, so it was cashed out")

    async def _picture(self, over: bool, words: str):
        higher, lower = (pictures.times(after) if (after := self.round.after(guess)) else "–"
                         for guess in ("higher", "lower"))
        return await asyncio.to_thread(pictures.higher_lower, self.round, over, higher, lower, words,
                                       "Result" if over else "Multiplier" if self.free else "Your bet is worth")

    async def playing(self):
        game, currency = self.round, await self.service.currency()
        now = self.bet.stake * game.worth // 100
        chances = {guess: round(float(game.chances(guess)) * 100) for guess in ("higher", "lower")}
        rows = [[
            Button("higher", f"Higher · {chances['higher']}%", GREEN, "🔼", off=not chances["higher"]),
            Button("lower", f"Lower · {chances['lower']}%", RED, "🔽", off=not chances["lower"]),
            Button("skip", f"Skip ({game.skips})", GREY, "⏭️", off=not game.skips),
            Button("out", f"{'Stop with' if self.free else 'Cash out'} {self.amount(now)}", GREY, self.stop,
                   off=not game.right),
        ]]
        text = self.head(currency) + (f"\n{self.note}" if self.note else "")
        return Screen(self.game, text, await self._picture(False, self.worth(game.worth, self.bet.stake)), rows,
                      f"{game.right} right so far. An ace is the lowest, a king the highest.",
                      alt=f"The card is {cards.name(game.card)}")

    async def result(self):
        words = f"{self.paid:,}" if self.paid else f"−{self.bet.stake:,}"
        if self.free:
            words = self.amount(self.paid) if self.paid else "Wrong"
        text = await self.verdict()
        if self.round.lost:
            text = f"❌ {cards.name(self.round.card)} was wrong. {text}"
        return Screen(self.game, text, await self._picture(True, words), below=await self.have(),
                      alt=f"The last card is {cards.name(self.round.card)}. {self.detail}")
