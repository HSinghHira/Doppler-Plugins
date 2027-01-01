"""Mines: 25 tiles, some hide bombs, and every gem makes the bet worth more."""

from dataclasses import dataclass, field
from math import comb

TILES = 25
BOMBS = (1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 18, 20, 24)


def multiplier(bombs: int, opened: int, edge: int) -> int:
    """What the bet is worth after so many gems. Exactly fair, less the share of the house."""
    if not opened:
        return 100
    return (100 - edge) * comb(TILES, opened) // comb(TILES - bombs, opened)


@dataclass
class Mines:
    rng: object
    bombs: int
    edge: int
    opened: list[int] = field(default_factory=list)
    hit: int | None = None

    def __post_init__(self):
        self.hidden = frozenset(self.rng.sample(range(TILES), self.bombs))

    @property
    def cleared(self) -> bool:
        return len(self.opened) == TILES - self.bombs

    @property
    def worth(self) -> int:
        return 0 if self.hit is not None else multiplier(self.bombs, len(self.opened), self.edge)

    @property
    def next(self) -> int:
        return 0 if self.cleared else multiplier(self.bombs, len(self.opened) + 1, self.edge)

    def open(self, tile: int) -> bool:
        """Whether there was a gem."""
        if tile in self.opened or self.hit is not None or not 0 <= tile < TILES:
            raise ValueError(tile)
        if tile in self.hidden:
            self.hit = tile
            return False
        self.opened.append(tile)
        return True

    def pick(self) -> int:
        """Any tile that is still closed."""
        return self.rng.choice([tile for tile in range(TILES) if tile not in self.opened])
