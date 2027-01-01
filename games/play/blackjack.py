"""Blackjack in Discord."""

import asyncio

from .. import pictures
from ..errors import GameError
from ..rules import cards
from ..rules.blackjack import Blackjack, total
from ..screen import BLUE, GREEN, GREY, Button, Screen
from .table import Table


class BlackjackTable(Table):
    game = "blackjack"
    round: Blackjack | None = None
    multiplied = False

    async def begin(self, interaction):
        self.round = Blackjack(self.rng, self.bet.stake)
        await self._go_on(interaction)

    async def _go_on(self, interaction):
        if not self.round.over:
            return await self.show(interaction)
        results = [self.round.outcome(hand) for hand in self.round.hands]
        ours = ", ".join("blackjack" if hand.blackjack else str(hand.points) for hand in self.round.hands)
        await self.pay(self.round.payout(), f"{ours} against {total(self.round.dealer)[0]}: {', '.join(results)}")
        return await self.finish(interaction)

    async def move(self, interaction, action, value):
        if not self.round.choices().get(action):
            raise GameError("That is not possible with this hand.")
        if action in ("double", "split"):
            await self.bank.more(self.owner, self.bet, self.round.hand.stake)
        self.round.act(action)
        await self._go_on(interaction)

    async def leave(self):
        """Stand on every hand, as a dealer would assume."""
        while not self.round.over:
            self.round.act("stand")
        await self.pay(self.round.payout(), "Nobody played on, so every hand stood")

    def _alt(self) -> str:
        dealer = self.round.dealer if self.round.over else self.round.dealer[:1]
        hands = "; ".join(" ".join(map(cards.name, hand.cards)) + f" = {hand.points}" for hand in self.round.hands)
        return f"Your cards: {hands}. Dealer: {' '.join(map(cards.name, dealer))}"

    async def playing(self):
        game, currency = self.round, await self.service.currency()
        choices, extra = game.choices(), game.hand.stake
        balance = extra if self.free else await self.service.economy.balance(self.owner)
        rows = [[
            Button("hit", "Hit", GREEN, "🃏"), Button("stand", "Stand", BLUE, "✋"),
            Button("double", "Double", GREY, "⏫", off=not choices["double"] or balance < extra),
            Button("split", "Split", GREY, "✂️", off=not choices["split"] or balance < extra),
        ]]
        text = self.head(currency)
        if len(game.hands) > 1:
            text += f"\nHand {game.at + 1} of {len(game.hands)} is next."
        return Screen(self.game, text, await asyncio.to_thread(pictures.blackjack, game), rows,
                      "Double takes exactly one more card and counts twice" if self.free else
                      "Doubling or splitting costs as much as your bet again", alt=self._alt())

    async def result(self):
        text = await self.verdict()
        if any(hand.blackjack for hand in self.round.hands) and self.tone() == "won":
            text = f"🂡 **Blackjack!** {text}"
        return Screen(self.game, text, await asyncio.to_thread(pictures.blackjack, self.round),
                      below=await self.have(), alt=self._alt())
