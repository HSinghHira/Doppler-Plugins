"""Blackjack with six decks. The dealer stands on every 17, and a blackjack pays 3 to 2."""

from dataclasses import dataclass, field

from .cards import DECK, value

DECKS = 6
MAX_HANDS = 4


def total(cards: list[int]) -> tuple[int, bool]:
    """The best value of a hand, and whether an ace still counts as 11."""
    points, aces = sum(map(value, cards)), sum(value(card) == 11 for card in cards)
    while points > 21 and aces:
        points, aces = points - 10, aces - 1
    return points, aces > 0


@dataclass
class Hand:
    cards: list[int]
    stake: int
    done: bool = False
    split: bool = False

    @property
    def points(self) -> int:
        return total(self.cards)[0]

    @property
    def blackjack(self) -> bool:
        return len(self.cards) == 2 and self.points == 21 and not self.split

    @property
    def bust(self) -> bool:
        return self.points > 21


@dataclass
class Blackjack:
    rng: object
    stake: int
    hands: list[Hand] = field(default_factory=list)
    dealer: list[int] = field(default_factory=list)
    at: int = 0
    over: bool = False

    def __post_init__(self):
        self.shoe = list(DECK) * DECKS
        self.rng.shuffle(self.shoe)
        cards = [self.shoe.pop() for _ in range(4)]
        self.hands, self.dealer = [Hand([cards[0], cards[2]], self.stake)], [cards[1], cards[3]]
        # With a blackjack on either side there is nothing to decide.
        if self.hands[0].blackjack or total(self.dealer)[0] == 21:
            self.over = True

    @property
    def hand(self) -> Hand:
        return self.hands[self.at]

    def choices(self) -> dict[str, bool]:
        hand, fresh = self.hand, len(self.hand.cards) == 2
        return {
            "hit": not self.over,
            "stand": not self.over,
            "double": not self.over and fresh,
            "split": not self.over and fresh and len(self.hands) < MAX_HANDS
            and value(hand.cards[0]) == value(hand.cards[1]),
        }

    def act(self, choice: str):
        """The caller has taken the coins for a double or a split already."""
        if not self.choices().get(choice):
            raise ValueError(choice)
        hand = self.hand
        if choice == "hit":
            hand.cards.append(self.shoe.pop())
        elif choice == "stand":
            hand.done = True
        elif choice == "double":
            hand.stake *= 2
            hand.cards.append(self.shoe.pop())
            hand.done = True
        else:
            aces = value(hand.cards[0]) == 11
            other = Hand([hand.cards.pop()], hand.stake, split=True)
            hand.split = True
            for half in (hand, other):
                half.cards.append(self.shoe.pop())
                half.done = aces    # As in casinos, split aces get one card each.
            self.hands.insert(self.at + 1, other)
        self._go_on()

    def _go_on(self):
        while self.at < len(self.hands):
            hand = self.hand
            if hand.done or hand.points >= 21:
                hand.done = True
                self.at += 1
            else:
                return
        self.at = len(self.hands) - 1
        self.over = True
        if any(not hand.bust for hand in self.hands):
            while total(self.dealer)[0] < 17:
                self.dealer.append(self.shoe.pop())

    def outcome(self, hand: Hand) -> str:
        """One of blackjack, won, push and lost."""
        points, dealer = hand.points, total(self.dealer)[0]
        theirs = len(self.dealer) == 2 and dealer == 21
        if hand.blackjack:
            return "push" if theirs else "blackjack"
        if hand.bust or theirs:
            return "lost"
        if dealer > 21 or points > dealer:
            return "won"
        return "push" if points == dealer else "lost"

    def payout(self) -> int:
        """Everything that goes back to the player, including stakes."""
        back = {"blackjack": 250, "won": 200, "push": 100, "lost": 0}
        return sum(hand.stake * back[self.outcome(hand)] // 100 for hand in self.hands)
