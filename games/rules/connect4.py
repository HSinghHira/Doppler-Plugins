"""Connect 4, and an opponent that thinks a few moves ahead."""

import time
from dataclasses import dataclass, field

COLUMNS, ROWS = 7, 6
LEVELS = {"easy": "Easy", "medium": "Medium", "hard": "Hard"}
_DEPTH = {"easy": 2, "medium": 4, "hard": 7}
_SLIPS = {"easy": 0.35, "medium": 0.1, "hard": 0.0}
# The middle columns take part in more lines.
_ORDER = (3, 2, 4, 1, 5, 0, 6)
LINES = tuple(
    tuple((column + step * dx, row + step * dy) for step in range(4))
    for column in range(COLUMNS) for row in range(ROWS) for dx, dy in ((1, 0), (0, 1), (1, 1), (1, -1))
    if column + 3 * dx < COLUMNS and 0 <= row + 3 * dy < ROWS
)
_THROUGH = {
    (column, row): tuple(line for line in LINES if (column, row) in line)
    for column in range(COLUMNS) for row in range(ROWS)
}


@dataclass
class Connect4:
    """Columns hold 0 and 1 for the players, from the bottom up."""

    columns: list[list[int]] = field(default_factory=lambda: [[] for _ in range(COLUMNS)])
    turn: int = 0
    last: tuple[int, int] | None = None
    line: tuple | None = None

    def open(self) -> list[int]:
        return [column for column in _ORDER if len(self.columns[column]) < ROWS]

    @property
    def full(self) -> bool:
        return not self.open()

    def at(self, place) -> int | None:
        column, row = place
        return self.columns[column][row] if row < len(self.columns[column]) else None

    def _made(self, place):
        player = self.at(place)
        return next((line for line in _THROUGH[place] if all(self.at(other) == player for other in line)), None)

    def drop(self, column: int):
        if not 0 <= column < COLUMNS or len(self.columns[column]) >= ROWS or self.line:
            raise ValueError(column)
        self.columns[column].append(self.turn)
        self.last = (column, len(self.columns[column]) - 1)
        self.line = self._made(self.last)
        self.turn = 1 - self.turn

    # ------------------------------------------------------------ the opponent

    def think(self, level: str, rng, seconds: float = 1.5) -> int:
        """The best column for whoever's turn it is. Takes a moment, so call it in a thread."""
        columns = self.open()
        if rng.random() < _SLIPS[level]:
            return rng.choice(columns)
        board = Connect4([list(column) for column in self.columns], self.turn)
        until, best = time.monotonic() + seconds, columns[0]
        for depth in range(1, _DEPTH[level] + 1):
            try:
                scored = [(board._try(column, depth, -10**6, 10**6, until), column) for column in columns]
            except TimeoutError:
                break
            top = max(score for score, _ in scored)
            best = rng.choice([column for score, column in scored if score == top])
        return best

    def _try(self, column: int, depth: int, low: int, high: int, until: float) -> int:
        """How good it is for the player whose turn it is to play there."""
        player = self.turn
        self.columns[column].append(player)
        try:
            if self._made((column, len(self.columns[column]) - 1)):
                return 10_000 + depth       # Sooner is better.
            self.turn = 1 - player
            return -self._search(depth - 1, -high, -low, until)
        finally:
            self.turn = player
            self.columns[column].pop()

    def _search(self, depth: int, low: int, high: int, until: float) -> int:
        if time.monotonic() > until:
            raise TimeoutError
        columns = self.open()
        if not columns:
            return 0
        if depth <= 0:
            return self._judge()
        best = -10**6
        for column in columns:
            best = max(best, self._try(column, depth, max(low, best), high, until))
            if best >= high:
                break
        return best

    def _judge(self) -> int:
        """Lines that can still become four, for the player whose turn it is."""
        score, mine = 0, self.turn
        for line in LINES:
            held = [self.at(place) for place in line]
            own, other = held.count(mine), held.count(1 - mine)
            if own and not other:
                score += (0, 1, 5, 25)[own]
            elif other and not own:
                score -= (0, 1, 5, 25)[other]
        return score
