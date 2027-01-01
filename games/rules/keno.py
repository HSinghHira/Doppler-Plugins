"""Keno: choose up to eight of 40 numbers, and ten are drawn."""

import math

NUMBERS, DRAWN, MOST = 40, 10, 8
# For each amount of chosen numbers: what so many hits pay, in hundredths of the bet.
PAYS = {
    1: {1: 385},
    2: {1: 170, 2: 530},
    3: {1: 110, 2: 200, 3: 1_700},
    4: {2: 260, 3: 700, 4: 5_500},
    5: {2: 150, 3: 400, 4: 1_800, 5: 15_000},
    6: {2: 100, 3: 250, 4: 900, 5: 4_000, 6: 50_000},
    7: {3: 250, 4: 700, 5: 2_500, 6: 15_000, 7: 80_000},
    8: {3: 200, 4: 400, 5: 1_200, 6: 4_000, 7: 20_000, 8: 100_000},
}


def draw(rng) -> list[int]:
    return rng.sample(range(1, NUMBERS + 1), DRAWN)


def worth(chosen, drawn) -> int:
    return PAYS[len(chosen)].get(len(set(chosen) & set(drawn)), 0)


def returned(count: int) -> float:
    """What goes back in the long run with so many numbers."""
    return sum(pays * math.comb(DRAWN, hits) * math.comb(NUMBERS - DRAWN, count - hits)
               for hits, pays in PAYS[count].items()) / math.comb(NUMBERS, count) / 100
