"""Baccarat with eight decks: bet on the player, the banker or a tie. Nobody has anything to decide after that."""

from dataclasses import dataclass, field

from .cards import DECK, rank

DECKS = 8
SIDES = {"player": "Player", "banker": "Banker", "tie": "Tie"}
# What comes back in hundredths, with the bet. The banker wins a little more often, so that pays a little less.
PAYS = {"player": 200, "banker": 195, "tie": 1000}
RETURNED = {"player": 0.9876, "banker": 0.9894, "tie": 0.9516}


def points(cards) -> int:
    """Pictures and tens count nothing, and only the last digit matters."""
    return sum(rank(card) if rank(card) < 10 else 0 for card in cards) % 10


def banker_draws(score: int, third: int | None) -> bool:
    """`third` is the value of the player's third card, or None without one."""
    if third is None:
        return score <= 5
    return score <= 2 or score == 3 and third != 8 or score == 4 and 2 <= third <= 7 \
        or score == 5 and 4 <= third <= 7 or score == 6 and third in (6, 7)


@dataclass
class Baccarat:
    rng: object
    side: str
    player: list[int] = field(default_factory=list)
    banker: list[int] = field(default_factory=list)

    def __post_init__(self):
        shoe = list(DECK) * DECKS
        cards = iter(self.rng.sample(shoe, 6))
        for _ in range(2):
            self.player.append(next(cards))
            self.banker.append(next(cards))
        if max(points(self.player), points(self.banker)) >= 8:
            return
        third = None
        if points(self.player) <= 5:
            self.player.append(next(cards))
            third = points(self.player[2:])
        if banker_draws(points(self.banker), third):
            self.banker.append(next(cards))

    @property
    def winner(self) -> str:
        ours, theirs = points(self.player), points(self.banker)
        return "tie" if ours == theirs else "player" if ours > theirs else "banker"

    @property
    def worth(self) -> int:
        if self.winner == self.side:
            return PAYS[self.side]
        return 100 if self.winner == "tie" else 0       # A tie gives the other bets back.
