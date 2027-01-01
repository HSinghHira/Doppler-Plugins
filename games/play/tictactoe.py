"""Tic-Tac-Toe in Discord, with a button for each field."""

import asyncio

from .. import scenes
from ..errors import GameError
from ..rules import tictactoe
from ..screen import BLUE, GREY, RED, Button, Menu, Screen
from .duel import PLAY, Duel

MARKS = ("❌", "⭕")


class TicTacToeDuel(Duel):
    game = "tictactoe"
    level = "medium"

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.first = 0
        self.board = tictactoe.TicTacToe()

    def options(self):
        if self.opponent or self.stake:
            return []
        return [Menu("level", "How good is the bot?", tuple((key, f"Bot: {name}", "") for key, name in
                                                          tictactoe.LEVELS.items()), self.level)]

    async def choose(self, action, value):
        if value in tictactoe.LEVELS:
            self.level = value

    def begin(self):
        # Take turns in going first. Against the bot too, because whoever starts cannot lose easily.
        self.board = tictactoe.TicTacToe(turn=self.first)
        self.first = 1 - self.first
        if self.against_bot and self.board.turn == 1:
            self.board.put(self.board.think(self.level, self.rng))

    def slow(self):
        return self.board.turn

    def may_press(self, member, action):
        if problem := super().may_press(member, action):
            return problem
        if self.phase == PLAY and action != "resign" and self.side(member) != self.board.turn:
            return "It is not your turn."
        return None

    async def move(self, interaction, action, value):
        side, board = self.side(interaction.user), self.board
        if action == "resign":
            await self.end(1 - side, f"{self.name(side)} gave up.")
            return await self.show(interaction)
        try:
            board.put(int(action[1:]) if action[:1] == "p" and action[1:].isdigit() else -1)
        except ValueError:
            raise GameError("That field is taken.") from None
        if self.against_bot and not self._over():
            board.put(await asyncio.to_thread(board.think, self.level, self.rng))
        if self._over():
            await self.end(1 - board.turn if board.line else None)
        return await self.show(interaction)

    def _over(self) -> bool:
        return bool(self.board.line) or self.board.full

    def name(self, side):
        return f"{MARKS[side]} {super().name(side)}"

    async def playing(self):
        cells = self.board.cells
        fields = [Button(f"p{at}", None, GREY if player is None else BLUE, "▪️" if player is None else MARKS[player],
                         off=player is not None) for at, player in enumerate(cells)]
        text = f"{self.name(0)} against {self.name(1)}"
        if self.phase == PLAY:
            text += f"\n{self.name(self.board.turn)} is next."
        rows = ["".join("·XO"[0 if player is None else player + 1] for player in cells[at:at + 3]) for at in (0, 3, 6)]
        return Screen(self.game, text, await asyncio.to_thread(scenes.tic_tac_toe, self.board),
                      [*(fields[at:at + 3] for at in (0, 3, 6)), [Button("resign", "Give up", RED, "🏳️")]],
                      alt="The rows: " + ", ".join(rows))
