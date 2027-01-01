"""Battleship: two seas with hidden ships, and an opponent that thinks about where yours could be."""

from dataclasses import dataclass, field

SIZE = 8
SHIPS = (4, 3, 3, 2, 2)
LEVELS = {"easy": "Easy", "medium": "Medium", "hard": "Hard"}
LETTERS = "ABCDEFGH"


def name(field_: int) -> str:
    """Fields are numbered row by row, and called A1 to H8."""
    return f"{LETTERS[field_ % SIZE]}{field_ // SIZE + 1}"


def read(text: str) -> int | None:
    word = "".join(text.split()).upper()
    if len(word) == 2 and word[1] in LETTERS:
        word = word[::-1]
    if len(word) != 2 or word[0] not in LETTERS or word[1] not in "12345678":
        return None
    return (int(word[1]) - 1) * SIZE + LETTERS.index(word[0])


def _spots(length: int) -> list[tuple[int, ...]]:
    """Everywhere a ship of this length fits."""
    found = []
    for row in range(SIZE):
        for column in range(SIZE):
            if column + length <= SIZE:
                found.append(tuple(row * SIZE + column + step for step in range(length)))
            if row + length <= SIZE:
                found.append(tuple((row + step) * SIZE + column for step in range(length)))
    return found


SPOTS = {length: _spots(length) for length in set(SHIPS)}


def _around(places) -> set[int]:
    return {(row + dy) * SIZE + column + dx for place in places for row, column in (divmod(place, SIZE),)
            for dx in (-1, 0, 1) for dy in (-1, 0, 1) if 0 <= row + dy < SIZE and 0 <= column + dx < SIZE}


def arrange(rng) -> list[tuple[int, ...]]:
    """A fleet in random places, where no two ships touch each other."""
    while True:
        fleet, taken = [], set()
        for length in SHIPS:
            free = [spot for spot in SPOTS[length] if taken.isdisjoint(spot)]
            if not free:
                break
            fleet.append(rng.choice(free))
            taken |= _around(fleet[-1])
        else:
            return fleet


@dataclass
class Sea:
    fleet: list[tuple[int, ...]]
    shots: list[int] = field(default_factory=list)

    def ship(self, place: int) -> tuple[int, ...] | None:
        return next((ship for ship in self.fleet if place in ship), None)

    @property
    def sunk(self) -> list[tuple[int, ...]]:
        return [ship for ship in self.fleet if all(place in self.shots for place in ship)]

    @property
    def over(self) -> bool:
        return len(self.sunk) == len(self.fleet)

    def fire(self, place: int) -> tuple[bool, tuple[int, ...] | None]:
        """Whether that was a hit, and the ship if it sank."""
        if place in self.shots or not 0 <= place < SIZE * SIZE:
            raise ValueError(place)
        self.shots.append(place)
        ship = self.ship(place)
        return ship is not None, ship if ship in self.sunk else None

    # ------------------------------------------------------------ the opponent

    def aim(self, level: str, rng) -> int:
        """Where to shoot, knowing only what shots have shown."""
        free = [place for place in range(SIZE * SIZE) if place not in self.shots]
        sunk = {place for ship in self.sunk for place in ship}
        hits = {place for place in self.shots if self.ship(place) and place not in sunk}
        empty = {place for place in self.shots if place not in hits} | _around(sunk)
        if level == "easy" and rng.random() < 0.85 or level == "medium" and not hits:
            return rng.choice([place for place in free if place not in empty] or free)
        # Count how many ways the ships that are left could lie across each field.
        scores = dict.fromkeys(free, 0)
        for length in (len(ship) for ship in self.fleet if ship not in self.sunk):
            for spot in SPOTS[length]:
                if not empty.isdisjoint(spot):
                    continue
                known = len(hits.intersection(spot))
                if hits and not known:
                    continue
                for place in spot:
                    if place in scores:
                        scores[place] += 1 + 30 * known * known
        best = max(scores.values())
        return rng.choice([place for place, score in scores.items() if score == best])
