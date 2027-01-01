"""Tic-Tac-Toe, also for the bot."""

import functools
from dataclasses import dataclass, field

LINES = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6))
LEVELS = {"easy": "easy", "medium": "medium", "hard": "cannot be beaten"}
_MISTAKES = {"easy": 0.75, "medium": 0.3, "hard": 0.0}


def _line(cells) -> tuple[int, ...] | None:
    return next((line for line in LINES if cells[line[0]] is not None and len({cells[at] for at in line}) == 1), None)


@functools.cache
def _value(cells: tuple, turn: int) -> int:
    """What the position is worth for whoever is next. An earlier win is worth more."""
    if _line(cells):
        return -10
    free = [at for at in range(9) if cells[at] is None]
    if not free:
        return 0
    best = max(-_value((*cells[:at], turn, *cells[at + 1:]), 1 - turn) for at in free)
    return best - (best > 0) + (best < 0)


@dataclass
class TicTacToe:
    turn: int = 0
    cells: list[int | None] = field(default_factory=lambda: [None] * 9)
    last: int | None = None

    @property
    def line(self) -> tuple[int, ...] | None:
        return _line(self.cells)

    @property
    def full(self) -> bool:
        return None not in self.cells

    def put(self, at: int):
        if not 0 <= at < 9 or self.cells[at] is not None or self.line:
            raise ValueError(at)
        self.cells[at], self.last, self.turn = self.turn, at, 1 - self.turn

    def think(self, level: str, rng) -> int:
        free = [at for at in range(9) if self.cells[at] is None]
        if rng.random() < _MISTAKES[level]:
            return rng.choice(free)
        cells, turn = tuple(self.cells), self.turn
        values = {at: -_value((*cells[:at], turn, *cells[at + 1:]), 1 - turn) for at in free}
        return rng.choice([at for at in free if values[at] == max(values.values())])
