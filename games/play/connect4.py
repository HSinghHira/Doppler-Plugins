"""Connect 4 in Discord, with a button for each column."""

import asyncio

from .. import pictures
from ..errors import GameError
from ..rules import connect4
from ..screen import GREY, RED, Button, Menu, Screen
from .duel import PLAY, Duel

DISCS = ("🔴", "🟡")


class Connect4Duel(Duel):
    game = "connect4"
    level = "medium"

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.first = 0
        self.board = connect4.Connect4()

    def options(self):
        if self.opponent or self.stake:
            return []
        return [Menu("level", "How good is the bot?", tuple((key, f"Bot: {name}", "") for key, name in
                                                          connect4.LEVELS.items()), self.level)]

    async def choose(self, action, value):
        if value in connect4.LEVELS:
            self.level = value

    def begin(self):
        # Take turns in going first, which is an advantage. Against the bot, the member always does.
        self.board = connect4.Connect4(turn=0 if self.against_bot else self.first)
        self.first = 1 - self.first

    def slow(self):
        return self.board.turn

    def may_press(self, member, action):
        if problem := super().may_press(member, action):
            return problem
        if self.phase == PLAY and action != "resign" and self.side(member) != self.board.turn:
            return "It is not your turn."
        return None

    async def move(self, interaction, action, value):
        side = self.side(interaction.user)
        if action == "resign":
            await self.end(1 - side, f"{self.name(side)} gave up.")
            return await self.show(interaction)
        column = int(action[1:]) if action[:1] == "c" and action[1:].isdigit() else -1
        if column not in self.board.open():
            raise GameError("That column is full.")
        self.board.drop(column)
        if self.against_bot and not self._over():
            # Thinking can take a moment, so answer Discord first.
            await interaction.response.defer()
            self.origin = interaction
            self.board.drop(await asyncio.to_thread(self.board.think, self.level, self.rng))
        if self._over():
            await self.end(1 - self.board.turn if self.board.line else None)
        return await self.show(interaction)

    def _over(self) -> bool:
        return bool(self.board.line) or self.board.full

    def name(self, side):
        return f"{DISCS[side]} {super().name(side)}"

    async def playing(self):
        columns = [Button(f"c{column}", str(column + 1), GREY, off=column not in self.board.open())
                   for column in range(connect4.COLUMNS)]
        text = f"{self.name(0)} against {self.name(1)}"
        if self.phase == PLAY:
            text += f"\n{self.name(self.board.turn)} is next."
        played = [f"column {column + 1}: " + " ".join("red" if player == 0 else "yellow" for player in discs)
                  for column, discs in enumerate(self.board.columns) if discs]
        return Screen(self.game, text, await asyncio.to_thread(pictures.connect4, self.board),
                      [columns[:4], [*columns[4:], Button("resign", "Give up", RED, "🏳️")]],
                      alt="From the bottom up, " + "; ".join(played) if played else "An empty board")
