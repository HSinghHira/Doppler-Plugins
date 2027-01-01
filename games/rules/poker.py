"""Texas Hold'em without a limit, for two to six players.

Everything is in chips. Players are numbered by their seat, and a seat never changes its number.
"""

from dataclasses import dataclass, field

from . import pokerhands
from .cards import DECK

SEATS = 6
STREETS = ("Before the flop", "Flop", "Turn", "River")
LEVEL = 6       # Hands until the blinds double.


@dataclass
class Seat:
    chips: int
    cards: list[int] = field(default_factory=list)
    bet: int = 0            # In this round of betting.
    put: int = 0            # In the whole hand.
    folded: bool = True
    acted: bool = False
    said: str = ""          # The last thing they did, to show it.
    gone: bool = False      # Left the table.

    @property
    def all_in(self) -> bool:
        return not self.folded and not self.chips


class Poker:
    def __init__(self, rng, chips: list[int]):
        self.rng, self.seats = rng, [Seat(amount) for amount in chips]
        self.start = max(chips)
        self.button = rng.randrange(len(chips))
        self.hand, self.board, self.street = 0, [], 0
        self.turn: int | None = None
        self.raise_by = 0
        self.won: dict[int, int] = {}       # What everybody got from the last hand.
        self.shown: set[int] = set()        # Whose cards everybody may see at the end.

    # ----------------------------------------------------------------- the table

    @property
    def blinds(self) -> tuple[int, int]:
        small = max(1, self.start // 100) * 2 ** min(20, max(0, self.hand - 1) // LEVEL)
        return small, small * 2

    @property
    def pot(self) -> int:
        return sum(seat.put for seat in self.seats)

    @property
    def over(self) -> bool:
        """Whether this hand is over."""
        return self.turn is None

    def able(self) -> list[int]:
        """Who can play another hand."""
        return [at for at, seat in enumerate(self.seats) if seat.chips and not seat.gone]

    def _after(self, at: int, among) -> int:
        """The next of some seats, going around the table."""
        return min(among, key=lambda seat: (seat - at - 1) % len(self.seats))

    def _in(self) -> list[int]:
        return [at for at, seat in enumerate(self.seats) if not seat.folded]

    # ------------------------------------------------------------------ one hand

    def deal(self):
        able = self.able()
        if len(able) < 2:
            raise ValueError("Two players are needed.")
        self.hand += 1
        self.deck = list(DECK)
        self.rng.shuffle(self.deck)
        self.board, self.street, self.won, self.shown = [], 0, {}, set()
        for at, seat in enumerate(self.seats):
            seat.cards = [self.deck.pop(), self.deck.pop()] if at in able else []
            seat.folded, seat.bet, seat.put, seat.acted, seat.said = at not in able, 0, 0, False, ""
        self.button = self._after(self.button, able)
        small, big = self.blinds
        # With two players, the button has the small blind.
        first = self.button if len(able) == 2 else self._after(self.button, able)
        second = self._after(first, able)
        self._put(first, small)
        self._put(second, big)
        self.seats[first].said, self.seats[second].said = "small blind", "big blind"
        self.raise_by = big
        self.turn = second
        self._next()

    def _put(self, at: int, amount: int):
        seat = self.seats[at]
        amount = min(amount, seat.chips)
        seat.chips, seat.bet, seat.put = seat.chips - amount, seat.bet + amount, seat.put + amount

    @property
    def highest(self) -> int:
        return max(seat.bet for seat in self.seats)

    def to_call(self, at: int) -> int:
        return min(self.highest - self.seats[at].bet, self.seats[at].chips)

    def raises(self, at: int) -> tuple[int, int] | None:
        """The lowest and highest total bet somebody can raise to, or None."""
        seat = self.seats[at]
        most = seat.bet + seat.chips
        others = [self.seats[other] for other in self._in() if other != at]
        # Once somebody has acted, a small all-in of another player does not let them raise again.
        if most <= self.highest or seat.acted or all(other.all_in for other in others):
            return None
        return min(most, self.highest + self.raise_by), most

    def fold(self):
        seat = self.seats[self.turn]
        seat.folded, seat.acted, seat.said = True, True, "folds"
        self._next()

    def call(self):
        amount, seat = self.to_call(self.turn), self.seats[self.turn]
        self._put(self.turn, amount)
        seat.acted = True
        seat.said = "checks" if not amount else "is all in" if seat.all_in else f"calls {amount:,}"
        self._next()

    def bet(self, total: int):
        """Raise, or open the betting, to this total."""
        allowed = self.raises(self.turn)
        if allowed is None or not allowed[0] <= total <= allowed[1]:
            raise ValueError(total)
        seat, before = self.seats[self.turn], self.highest
        self._put(self.turn, total - seat.bet)
        if total - before >= self.raise_by:
            self.raise_by = total - before
            for other in self.seats:
                other.acted = False
        seat.acted = True
        seat.said = "is all in" if seat.all_in else f"raises to {total:,}" if before else f"bets {total:,}"
        self._next()

    def leave(self, at: int):
        """Somebody stands up. What they have put in stays in the pot."""
        seat = self.seats[at]
        seat.gone = True
        if self.over or seat.folded:
            return
        if self.turn == at:
            self.fold()
        elif not seat.all_in:
            seat.folded, seat.acted, seat.said = True, True, "left"
            if len(self._in()) == 1:
                self._finish()

    def _next(self):
        """Whose turn is it? If nobody can do anything, go on with the next cards."""
        while True:
            playing = self._in()
            if len(playing) == 1:
                return self._finish()
            waiting = [at for at in playing if self.seats[at].chips
                       and (self.to_call(at) or not self.seats[at].acted)]
            # Alone against players who are all in, there is nothing left to bet.
            if len([at for at in playing if self.seats[at].chips]) == 1 and not self.to_call(
                    next(at for at in playing if self.seats[at].chips)):
                waiting = []
            if waiting:
                self.turn = self._after(self.turn, waiting)
                return None
            if self.street == 3:
                return self._finish()
            self.street += 1
            self.board += [self.deck.pop() for _ in range(3 if self.street == 1 else 1)]
            self.raise_by = self.blinds[1]
            for seat in self.seats:
                seat.bet, seat.acted = 0, False
                if not seat.folded and not seat.all_in:
                    seat.said = ""
            self.turn = self.button

    def _finish(self):
        """Give the pot to the best hands. Nobody wins more from another player than they put in themselves."""
        playing = self._in()
        self.turn = None
        if len(playing) > 1:
            self.shown = set(playing)
        strengths = {at: pokerhands.strength(self.seats[at].cards + self.board) if len(playing) > 1 else (0,)
                     for at in playing}
        put = [seat.put for seat in self.seats]
        while any(put):
            among = [at for at in playing if put[at]]
            if not among:       # More than any of them could match goes back to whoever put it in.
                for at, amount in enumerate(put):
                    self._win(at, amount)
                break
            level = min(put[at] for at in among)
            part = sum(min(level, amount) for amount in put)
            put = [max(0, amount - level) for amount in put]
            best = max(strengths[at] for at in among)
            winners = sorted((at for at in among if strengths[at] == best),
                             key=lambda at: (at - self.button - 1) % len(self.seats))
            for index, at in enumerate(winners):
                self._win(at, part // len(winners) + (index < part % len(winners)))

    def _win(self, at: int, amount: int):
        if amount:
            self.seats[at].chips += amount
            self.won[at] = self.won.get(at, 0) + amount

    # --------------------------------------------------------------- for the bots

    def think(self, tries: int = 60):
        """What a bot does: fold, call, or a total to raise to. It only knows its own cards."""
        at, seat = self.turn, self.seats[self.turn]
        unknown = [card for card in DECK if card not in seat.cards and card not in self.board]
        others, good = len(self._in()) - 1, 0.0
        for _ in range(tries):
            cards = self.rng.sample(unknown, 5 - len(self.board) + 2 * others)
            board = self.board + cards[2 * others:]
            mine = pokerhands.strength(seat.cards + board)
            best = max(pokerhands.strength(cards[2 * other:2 * other + 2] + board) for other in range(others))
            good += 1 if mine > best else 0.5 if mine == best else 0
        chance, price, allowed = good / tries, self.to_call(at), self.raises(at)
        fair, mood = 1 / (others + 1), self.rng.random()
        if allowed and (chance > fair * 1.35 + 0.1 and mood < 0.75 or mood < 0.06):
            size = self.highest + round((self.pot + price) * (0.5 if mood < 0.45 else 0.8))
            total = max(allowed[0], min(allowed[1], size))
            # Everything only with a hand that is worth it.
            if total < allowed[1] or chance > 0.7:
                return total
        return "call" if not price or chance * 1.05 > price / (self.pot + price) else "fold"
