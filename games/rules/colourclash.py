"""Colour Clash: get rid of your cards by colour or by number, and make the others draw."""

from dataclasses import dataclass, field
from typing import NamedTuple

SEATS = 6
HAND = 6
MOST = 30           # Nobody has to hold more cards than this.
COLOURS = {"red": "Fire", "yellow": "Sun", "green": "Leaf", "blue": "Wave"}
SIGNS = {"red": "🔴", "yellow": "🟡", "green": "🟢", "blue": "🔵"}
BLOCK, TURN, TWO, JOKER, THREE = "block", "turn", "+2", "joker", "+3"
LABELS = {BLOCK: "Block", TURN: "Turn around", TWO: "+2", JOKER: "Joker", THREE: "Joker +3"}


class Card(NamedTuple):
    colour: str         # Empty for a joker, until somebody plays it and chooses one.
    face: str

    @property
    def joker(self) -> bool:
        return self.face in (JOKER, THREE)


def name(card: Card) -> str:
    label = LABELS.get(card.face, card.face)
    return f"{SIGNS[card.colour]} {COLOURS[card.colour]} {label}" if card.colour else f"🃏 {label}"


DECK = tuple(
    [Card(colour, face) for colour in COLOURS for face in (*"123456789", BLOCK, TURN, TWO) for _ in range(2)]
    + [Card("", JOKER)] * 4 + [Card("", THREE)] * 4)
_ORDER = {colour: place for place, colour in enumerate((*COLOURS, ""))}


def sort(cards: list[Card]) -> list[Card]:
    return sorted(cards, key=lambda card: (_ORDER[card.colour], len(card.face), card.face))


@dataclass
class Clash:
    """Hands are in the order of the seats. None stands for somebody who left."""

    rng: object
    seats: int
    hands: list = field(init=False)
    pile: list[Card] = field(init=False)
    stock: list[Card] = field(init=False)
    turn: int = 0
    way: int = 1
    drawn: bool = False             # Whoever's turn it is took a card, and may still play it.
    winner: int | None = None

    def __post_init__(self):
        self.stock = list(DECK)
        self.rng.shuffle(self.stock)
        self.hands = [sort([self.stock.pop() for _ in range(HAND)]) for _ in range(self.seats)]
        # The first card on the table has a number, so that it does nothing.
        first = next(at for at in range(len(self.stock) - 1, -1, -1) if self.stock[at].face.isdigit())
        self.pile = [self.stock.pop(first)]
        self.turn = self.rng.randrange(self.seats)

    @property
    def top(self) -> Card:
        return self.pile[-1]

    @property
    def over(self) -> bool:
        return self.winner is not None

    def playing(self) -> list[int]:
        return [seat for seat, hand in enumerate(self.hands) if hand is not None]

    def fits(self, card: Card) -> bool:
        return card.joker or card.colour == self.top.colour or card.face == self.top.face

    def possible(self, seat: int) -> list[Card]:
        """Cards that fit, each only once. After drawing, only the new one can be played."""
        cards = self.hands[seat][-1:] if self.drawn else self.hands[seat]
        return list(dict.fromkeys(card for card in cards if self.fits(card)))

    def after(self, seat: int, steps: int = 1) -> int:
        """Who comes next, without those who left."""
        while steps:
            seat = (seat + self.way) % self.seats
            steps -= self.hands[seat] is not None
        return seat

    def _take(self, seat: int, count: int) -> int:
        taken = 0
        for _ in range(count):
            if not self.stock:
                # All but the top card are shuffled again. Jokers forget the colour that was chosen.
                self.stock = [Card("", card.face) if card.joker else card for card in self.pile[:-1]]
                self.pile = self.pile[-1:]
                self.rng.shuffle(self.stock)
            if not self.stock or len(self.hands[seat]) >= MOST:
                break
            self.hands[seat].append(self.stock.pop())
            taken += 1
        return taken

    def play(self, card: Card, colour: str = "") -> tuple[int, int] | None:
        """Play a card for whoever's turn it is. Returns who was hit by it, and how many cards they drew."""
        seat = self.turn
        if self.over or card not in self.possible(seat) or card.joker and colour not in COLOURS:
            raise ValueError(card)
        self.hands[seat].remove(card)
        self.hands[seat] = sort(self.hands[seat])
        self.pile.append(Card(colour, card.face) if card.joker else card)
        self.drawn = False
        if not self.hands[seat]:
            self.winner = seat
            return None
        if card.face == TURN:
            self.way = -self.way
        hit, steps = None, 1
        # With two players, turning around gives you another go, like a block.
        if card.face in (BLOCK, TWO, THREE) or card.face == TURN and len(self.playing()) == 2:
            other = self.after(seat)
            hit, steps = (other, self._take(other, {TWO: 2, THREE: 3}.get(card.face, 0))), 2
            self.hands[other] = sort(self.hands[other])
        self.turn = self.after(seat, steps)
        return hit

    def draw(self) -> Card | None:
        """Take a card. When it fits, it can be played right away, and otherwise the turn is over."""
        if self.over or self.drawn:
            raise ValueError("draw")
        seat = self.turn
        card = self.hands[seat][-1] if self._take(seat, 1) else None
        if card is not None and self.fits(card):
            self.drawn = True
        else:
            self._next()
        return card

    def keep(self):
        """Do not play the card that was drawn."""
        if self.over or not self.drawn:
            raise ValueError("keep")
        self._next()

    def _next(self):
        seat, self.drawn = self.turn, False
        self.hands[seat] = sort(self.hands[seat])
        self.turn = self.after(seat)

    def leave(self, seat: int):
        """The cards go back under the others. Whoever is left alone wins."""
        cards, mine = self.hands[seat], self.turn == seat
        self.stock = [*cards, *self.stock]
        following = self.after(seat) if len(self.playing()) > 1 else seat
        self.hands[seat] = None
        if mine:
            self.turn, self.drawn = following, False
        if len(self.playing()) == 1 and not self.over:
            self.winner = self.playing()[0]

    # ------------------------------------------------------------ bots

    def think(self) -> tuple[Card, str] | None:
        """A card and a colour for a bot, or None when it has to draw or keep what it drew."""
        seat = self.turn
        hand, cards = self.hands[seat], self.possible(seat)
        if not cards:
            return None
        counts = {colour: sum(card.colour == colour for card in hand) for colour in COLOURS}
        best = max(COLOURS, key=lambda colour: (counts[colour], self.rng.random()))
        danger = len(self.hands[self.after(seat)]) <= 2

        def worth(card: Card) -> float:
            """Keep jokers for later, unless the next player is about to win."""
            score = counts.get(card.colour, 0) + self.rng.random()
            if card.face in (BLOCK, TWO, THREE):
                score += 20 if danger else 2
            return score - (0 if danger and card.face == THREE else 15 * card.joker)

        return max(cards, key=worth), best
