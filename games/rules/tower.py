"""Tower: climb floor by floor. Each floor hides traps, and every floor makes the bet worth more."""

from dataclasses import dataclass, field
from fractions import Fraction

FLOORS = 8
# Doors on each floor, and how many of them hide a trap.
LEVELS = {"easy": ("Easy", 4, 1), "medium": ("Medium", 3, 1), "hard": ("Hard", 2, 1), "expert": ("Expert", 3, 2)}


def multiplier(level: str, climbed: int, edge: int) -> int:
    if not climbed:
        return 100
    _, doors, traps = LEVELS[level]
    return int(Fraction(doors, doors - traps) ** climbed * (100 - edge))


@dataclass
class Tower:
    rng: object
    level: str
    edge: int
    way: list[int] = field(default_factory=list)    # The door taken on each floor.
    fallen: bool = False

    def __post_init__(self):
        self.traps = [frozenset(self.rng.sample(range(self.doors), LEVELS[self.level][2])) for _ in range(FLOORS)]

    @property
    def doors(self) -> int:
        return LEVELS[self.level][1]

    @property
    def climbed(self) -> int:
        return len(self.way) - self.fallen

    @property
    def on_top(self) -> bool:
        return self.climbed == FLOORS

    @property
    def worth(self) -> int:
        return 0 if self.fallen else multiplier(self.level, self.climbed, self.edge)

    @property
    def next(self) -> int:
        return 0 if self.on_top else multiplier(self.level, self.climbed + 1, self.edge)

    def enter(self, door: int) -> bool:
        """Whether it was safe."""
        if self.fallen or self.on_top or not 0 <= door < self.doors:
            raise ValueError(door)
        self.fallen = door in self.traps[len(self.way)]
        self.way.append(door)
        return not self.fallen
