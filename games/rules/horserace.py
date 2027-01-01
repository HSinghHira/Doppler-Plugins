"""Horse Race: six horses, and the better one is, the less it pays."""

from dataclasses import dataclass, field

HORSES = 6
NAMES = (
    "Thunder", "Biscuit", "Comet", "Pepper", "Shadow", "Clover", "Rocket", "Maple", "Storm", "Cookie", "Blaze", "Pixel",
    "Echo", "Domino", "Breeze", "Muffin", "Lightning", "Pumpkin", "Ranger", "Misty", "Turbo", "Hazel", "Nacho", "Juno",
)
_STRENGTHS = (30, 23, 18, 13, 9, 7)
STEPS = 30          # Moments in which the race is shown.


@dataclass
class Race:
    """`edge` is what the house keeps, in percent."""

    rng: object
    edge: int = 3
    names: list[str] = field(init=False)
    strengths: list[int] = field(init=False)
    order: list[int] = field(init=False, default_factory=list)     # The winner first, once the race was run.

    def __post_init__(self):
        self.names = self.rng.sample(NAMES, HORSES)
        self.strengths = [strength * 10 + self.rng.randrange(-15, 16) for strength in _STRENGTHS]
        self.rng.shuffle(self.strengths)

    def chance(self, horse: int) -> float:
        return self.strengths[horse] / sum(self.strengths)

    def pays(self, horse: int) -> int:
        """What comes back in hundredths, with the bet."""
        return (100 - self.edge) * sum(self.strengths) // self.strengths[horse]

    def run(self) -> list[int]:
        """Who comes first, second and so on. Each place is drawn from those that are left."""
        left = list(range(HORSES))
        while left:
            at = self.rng.randrange(sum(self.strengths[horse] for horse in left))
            for horse in left:
                at -= self.strengths[horse]
                if at < 0:
                    break
            left.remove(horse)
            self.order.append(horse)
        return self.order

    def worth(self, horse: int) -> int:
        return self.pays(horse) if self.order and self.order[0] == horse else 0


def ways(order: list[int], rng) -> list[list[float]]:
    """How far each horse is at every step, from 0 to 1 for the finish. Who leads changes on the way."""
    found = [[] for _ in order]
    for place, horse in enumerate(order):
        end = 1.0 - (0.0 if place == 0 else 0.045 + 0.035 * place)
        # Every horse is faster at other times, and that evens out at the end.
        speeds = [0.55 + rng.random() for _ in range(6)]
        pace = [speeds[step * len(speeds) // STEPS] for step in range(STEPS)]
        total, gone = sum(pace), 0.0
        for speed in pace:
            gone += speed
            found[horse].append(end * gone / total)
    return found
