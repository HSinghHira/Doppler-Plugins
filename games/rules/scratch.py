"""Scratch cards: nine fields, and three of the same symbol win. What is on a card is certain when it is bought."""

from dataclasses import dataclass, field

FIELDS = 9
# What three of a symbol pay in hundredths of the price, and how many of 10,000 cards win that.
PRIZES = {
    "star": (10_000, 10), "seven": (5_000, 20), "gem": (2_000, 80), "bell": (1_000, 150), "clover": (500, 300),
    "lemon": (200, 900), "cherry": (100, 1_200),
}


def returned() -> float:
    return sum(pays * cards for pays, cards in PRIZES.values()) / 1_000_000


@dataclass
class Card:
    rng: object
    prize: str | None = None
    fields: list[str] = field(default_factory=list)
    open: set[int] = field(default_factory=set)

    def __post_init__(self):
        number = self.rng.randrange(10_000)
        for name, (_, cards) in PRIZES.items():
            if number < cards:
                self.prize = name
                break
            number -= cards
        # No other symbol may be there three times.
        rest = [name for name in PRIZES for _ in range(2) if name != self.prize]
        fields = [self.prize] * 3 if self.prize else []
        self.fields = fields + self.rng.sample(rest, FIELDS - len(fields))
        self.rng.shuffle(self.fields)

    @property
    def worth(self) -> int:
        return PRIZES[self.prize][0] if self.prize else 0

    @property
    def winning(self) -> set[int]:
        return {place for place, name in enumerate(self.fields) if name == self.prize}

    @property
    def done(self) -> bool:
        """Whether everything that matters has been scratched."""
        return len(self.open) == FIELDS or bool(self.prize) and self.winning <= self.open
