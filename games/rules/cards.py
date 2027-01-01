"""Playing cards, as numbers from 0 to 51: 13 ranks from ace to king in each of 4 suits."""

RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
SUITS = ("♠", "♥", "♣", "♦")
DECK = tuple(range(52))


def rank(card: int) -> int:
    """From 1 for an ace to 13 for a king."""
    return card % 13 + 1


def name(card: int) -> str:
    return RANKS[card % 13] + SUITS[card // 13]


def value(card: int) -> int:
    """In Blackjack, with 11 for an ace."""
    return 11 if rank(card) == 1 else min(rank(card), 10)
