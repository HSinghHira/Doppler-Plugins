"""How good poker hands are, from five to seven cards."""

from collections import Counter

from .cards import rank

NAMES = ("High card", "Pair", "Two pairs", "Three of a kind", "Straight", "Flush", "Full house", "Four of a kind",
         "Straight flush", "Royal flush")
(HIGH, PAIR, TWO_PAIRS, THREE, STRAIGHT, FLUSH, FULL_HOUSE, FOUR, STRAIGHT_FLUSH, ROYAL) = range(10)


def high(card: int) -> int:
    """The rank with the ace on top, from 2 to 14."""
    return 14 if rank(card) == 1 else rank(card)


def _straight(ranks: set[int]) -> int:
    """The highest card of the best straight, or 0. The ace also counts as a one."""
    ranks = ranks | {1} if 14 in ranks else ranks
    return next((top for top in range(14, 4, -1) if all(top - step in ranks for step in range(5))), 0)


def strength(cards) -> tuple:
    """The best five cards as something to compare: the kind of hand, then the ranks that decide."""
    suits = Counter(card // 13 for card in cards)
    suit, count = suits.most_common(1)[0]
    if count >= 5:
        flush = {high(card) for card in cards if card // 13 == suit}
        if top := _straight(flush):
            return (ROYAL, top) if top == 14 else (STRAIGHT_FLUSH, top)
    groups = sorted(Counter(map(high, cards)).items(), key=lambda item: (-item[1], -item[0]))
    (first, most), ranks = groups[0], {number for number, _ in groups}

    def others(*used, number: int) -> tuple:
        return tuple(sorted(ranks - set(used), reverse=True)[:number])

    if most == 4:
        return FOUR, first, *others(first, number=1)
    pairs = [number for number, times in groups[1:] if times >= 2]
    if most == 3 and pairs:
        return FULL_HOUSE, first, max(pairs)
    if count >= 5:
        return FLUSH, *sorted(flush, reverse=True)[:5]
    if top := _straight(ranks):
        return STRAIGHT, top
    if most == 3:
        return THREE, first, *others(first, number=2)
    if most == 2 and pairs:
        return TWO_PAIRS, first, pairs[0], *others(first, pairs[0], number=1)
    if most == 2:
        return PAIR, first, *others(first, number=3)
    return HIGH, *others(number=5)


def name(cards) -> str:
    return NAMES[strength(cards)[0]]
