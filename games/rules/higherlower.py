"""Higher or Lower: is the next card higher or lower? The same rank changes nothing."""

from dataclasses import dataclass, field
from fractions import Fraction

from .cards import rank

SKIPS = 3
LONGEST = 25


@dataclass
class HigherLower:
    rng: object
    edge: int
    cards: list[int] = field(default_factory=list)
    worth_exact: Fraction = Fraction(1)
    right: int = 0
    skips: int = SKIPS
    lost: bool = False

    def __post_init__(self):
        self.cards.append(self._draw())

    def _draw(self) -> int:
        return self.rng.randrange(52)

    @property
    def card(self) -> int:
        return self.cards[-1]

    def chances(self, guess: str) -> Fraction:
        """How likely a guess is right, without the same rank, which does not count."""
        better = 13 - rank(self.card) if guess == "higher" else rank(self.card) - 1
        return Fraction(better, 12)

    def _worth(self, exact: Fraction) -> int:
        return int(exact * (100 - self.edge))

    @property
    def worth(self) -> int:
        """In hundredths. Before the first right guess, the bet goes back as it is."""
        return 0 if self.lost else self._worth(self.worth_exact) if self.right else 100

    def after(self, guess: str) -> int:
        """What the bet would be worth."""
        chance = self.chances(guess)
        return self._worth(self.worth_exact / chance) if chance else 0

    @property
    def finished(self) -> bool:
        return self.lost or self.right >= LONGEST

    def guess(self, guess: str) -> str:
        """One of right, wrong and same."""
        chance, before = self.chances(guess), rank(self.card)
        if not chance or self.finished:
            raise ValueError(guess)
        self.cards.append(self._draw())
        now = rank(self.card)
        if now == before:
            return "same"
        if (now > before) != (guess == "higher"):
            self.lost = True
            return "wrong"
        self.worth_exact /= chance
        self.right += 1
        return "right"

    def skip(self):
        if not self.skips or self.finished:
            raise ValueError("skip")
        self.skips -= 1
        self.cards.append(self._draw())
