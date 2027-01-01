"""Rock Paper Scissors in Discord. Nobody sees what the other one chose before both have."""

import asyncio

from .. import pictures
from ..errors import GameError
from ..rules import rps
from ..screen import GREY, Button, Menu, Screen
from .duel import OVER, Duel

EMOJIS = {"rock": "✊", "paper": "✋", "scissors": "✌️"}


class RpsDuel(Duel):
    game = "rps"
    needed = 1

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.begin()

    def options(self):
        return [Menu("length", "How long?", tuple((str(key), name, "") for key, name in rps.LENGTHS.items()),
                     str(self.needed))]

    async def choose(self, action, value):
        if value in map(str, rps.LENGTHS):
            self.needed = int(value)

    def begin(self):
        self.chosen: list[str | None] = [None, None]
        self.scores, self.last, self.won = [0, 0], None, None

    def slow(self):
        waiting = [side for side in (0, 1) if self.chosen[side] is None]
        return waiting[0] if len(waiting) == 1 else None

    def detail(self):
        return f"{self.scores[0]} to {self.scores[1]}"

    async def move(self, interaction, action, value):
        side = self.side(interaction.user)
        if action not in rps.HANDS:
            raise GameError("Choose rock, paper or scissors.")
        if self.chosen[side]:
            raise GameError("You have chosen already. Wait for the other one.")
        self.chosen[side] = action
        if self.against_bot:
            self.chosen[1] = self.rng.choice(list(rps.HANDS))
        if None not in self.chosen:
            self.last, self.won = tuple(self.chosen), rps.winner(*self.chosen)
            self.chosen = [None, None]
            if self.won is not None:
                self.scores[self.won] += 1
                if self.scores[self.won] >= self.needed:
                    await self.end(self.won)
        await self.show(interaction)

    async def playing(self):
        # Once somebody has chosen for the next round, the last one is over.
        fresh = self.phase != OVER and any(self.chosen)
        shown = (None, None) if self.last is None or fresh else self.last
        won = None if fresh else self.won
        lines = [f"{self.name(0)} against {self.name(1)}"]
        if self.needed > 1:
            lines.append(f"{rps.LENGTHS[self.needed]} · {self.scores[0]} : {self.scores[1]}")
        if self.last and not fresh:
            one, other = (rps.HANDS[hand] for hand in self.last)
            lines.append(f"{one} against {other}: " + (
                "a draw. Choose again!" if won is None else f"{self.name(won)} got it!"))
        lines += [f"✅ {self.name(side)} has chosen." for side in (0, 1) if self.chosen[side]]
        picture = await asyncio.to_thread(pictures.hands, shown, tuple(self.scores), self.needed, won)
        return Screen(self.game, "\n".join(lines), picture,
                      [[Button(hand, name, GREY, EMOJIS[hand]) for hand, name in rps.HANDS.items()]],
                      "The other one cannot see what you choose" if not self.against_bot else "",
                      alt=f"{shown[0] or 'hidden'} against {shown[1] or 'hidden'}")
