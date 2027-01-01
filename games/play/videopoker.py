"""Video Poker in Discord, with a button to hold each card."""

import asyncio

from .. import scenes
from ..errors import GameError
from ..rules import cards, pokerhands, videopoker
from ..screen import BLUE, GREEN, GREY, Button, Screen
from .table import Table


class VideoPokerTable(Table):
    game = "videopoker"
    round: videopoker.VideoPoker | None = None

    async def begin(self, interaction):
        self.round = videopoker.VideoPoker(self.rng)
        await self.show(interaction)

    async def move(self, interaction, action, value):
        if action == "draw":
            await self._draw()
            return await self.finish(interaction)
        if action[:1] != "h" or action[1:] not in tuple("01234"):
            raise GameError("Choose which cards to hold.")
        self.round.toggle(int(action[1:]))
        return await self.show(interaction)

    async def _draw(self):
        self.round.draw()
        await self.settle(self.round.worth, self._hand())

    def _hand(self) -> str:
        kind = videopoker.winning(self.round.cards)
        return pokerhands.name(self.round.cards) if kind is None else videopoker.label(kind)

    async def leave(self):
        """Keep what is worth keeping, and change the rest."""
        self.round.held = self.round.held or videopoker.advice(self.round.cards)
        await self._draw()

    async def _picture(self):
        worth = self.paid if self.round.over else self.bet.stake * self.round.worth // 100
        tone = self.tone() if self.round.over else "won" if worth else ""
        return await asyncio.to_thread(scenes.video_poker, self.round, 0 if self.free else self.bet.stake,
                                       self.amount(worth), tone)

    def _alt(self) -> str:
        return f"Your cards: {' '.join(map(cards.name, self.round.cards))}, {self._hand()}"

    async def playing(self):
        currency, game = await self.service.currency(), self.round
        holds = [Button(f"h{place}", cards.name(card), BLUE if place in game.held else GREY,
                        "📌" if place in game.held else None) for place, card in enumerate(game.cards)]
        new = 5 - len(game.held)
        label = f"Change {new} card{'s' * (new != 1)}" if new else "Keep all five"
        return Screen(
            self.game, f"{self.head(currency)}\nChoose the cards you want to hold.",
            await self._picture(), [holds, [Button("draw", label, GREEN, "🔄")]], "Cards can be changed once",
            alt=self._alt())

    async def result(self):
        return Screen(self.game, f"**{self._hand()}**\n{await self.verdict()}", await self._picture(),
                      below=await self.have(), alt=self._alt())
