"""Video Poker, known as Jacks or Better: five cards, change any of them once. A pair counts from jacks."""

from dataclasses import dataclass, field

from . import pokerhands as hands
from .cards import DECK

# What each hand pays, in hundredths of the bet.
PAYS = {
    hands.ROYAL: 80_000, hands.STRAIGHT_FLUSH: 5_000, hands.FOUR: 2_500, hands.FULL_HOUSE: 800, hands.FLUSH: 500,
    hands.STRAIGHT: 400, hands.THREE: 300, hands.TWO_PAIRS: 200, hands.PAIR: 100,
}
JACK = 11
RETURNED = 0.973    # With the best choice for every hand, which others worked out for this table long ago.


def label(kind: int) -> str:
    return "Jacks or better" if kind == hands.PAIR else hands.NAMES[kind]


def winning(cards) -> int | None:
    """The kind of hand, if it pays."""
    kind, first, *_ = hands.strength(cards)
    return kind if kind in PAYS and (kind != hands.PAIR or first >= JACK) else None


def advice(cards) -> set[int]:
    """Cards worth keeping when nobody decides: what pays already, or every pair and high card."""
    if winning(cards) in (hands.STRAIGHT, hands.FLUSH, hands.FULL_HOUSE, hands.STRAIGHT_FLUSH, hands.ROYAL):
        return set(range(5))
    ranks = [hands.high(card) for card in cards]
    groups = {place for place, number in enumerate(ranks) if ranks.count(number) > 1}
    return groups or {place for place, number in enumerate(ranks) if number >= JACK}


@dataclass
class VideoPoker:
    rng: object
    held: set[int] = field(default_factory=set)
    over: bool = False

    def __post_init__(self):
        self.deck = list(DECK)
        self.rng.shuffle(self.deck)
        self.cards = [self.deck.pop() for _ in range(5)]
        self.held = advice(self.cards) if winning(self.cards) is not None else set()

    def toggle(self, place: int):
        if self.over or not 0 <= place < 5:
            raise ValueError(place)
        self.held ^= {place}

    def draw(self):
        self.cards = [card if place in self.held else self.deck.pop() for place, card in enumerate(self.cards)]
        self.over = True

    @property
    def worth(self) -> int:
        return PAYS.get(winning(self.cards), 0)
