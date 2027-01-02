"""The settings, and who may play and bet."""

from dataclasses import dataclass, fields

from .catalog import BETTING, CASINO, GAMES

MAX_COINS = 1_000_000_000
# The lowest and highest value of each number in the settings.
LIMITS = {
    "bet_min": (1, 1_000_000), "bet_max": (1, 100_000_000), "bet_first": (1, 1_000_000), "loss_day": (0, MAX_COINS),
    "win_max": (0, MAX_COINS), "edge": (0, 20), "wait": (0, 300), "trivia_seconds": (10, 60),
    "trivia_coins": (0, 10_000), "trivia_day": (0, 1_000_000), "hangman_coins": (0, 10_000),
    "counting_every": (0, 1_000_000), "counting_coins": (0, 1_000_000), "counting_chances": (0, 10),
    "counting_pause": (0, 10_080),
    "ticket_price": (1, 1_000_000), "ticket_most": (1, 10_000), "draw_hours": (1, 720), "pot_extra": (0, MAX_COINS),
    "wins_from": (1, MAX_COINS), "room_hours": (1, 720), "room_most": (1, 50),
    **{f"most_{game}": (0, 100_000_000) for game in BETTING},
}
# Settings with choices. The first one is the default.
CHOICES = {
    "counting_mistake": (
        ("reset", "Start again from 1"), ("hundred", "Go back to the last full hundred"),
        ("ten", "Go back to the last full ten"), ("keep", "Carry on, nothing is lost"),
    ),
    "counting_turns": (
        ("ignore", "Do not count, somebody else has to go on"), ("mistake", "Are a mistake, like a wrong number"),
        ("allow", "Are allowed"),
    ),
}


def ids(text: str) -> list[int]:
    return [int(part) for part in text.split(",") if part.isascii() and part.isdigit()]


@dataclass(frozen=True)
class Config:
    gambling: bool              # Whether games can be played for coins at all.
    prizes: bool                # Whether Trivia, Hangman and Counting give coins.
    bet_min: int
    bet_max: int
    bet_first: int
    loss_day: int
    win_max: int
    edge: int
    wait: int
    trivia_seconds: int
    trivia_coins: int
    trivia_day: int
    hangman_coins: int
    counting_channel_id: int
    counting_every: int
    counting_coins: int
    counting_mistake: str
    counting_chances: int
    counting_turns: str
    counting_pause: int
    counting_sums: bool
    counting_reactions: bool
    counting_guard: bool
    counting_tidy: bool
    counting_banners: bool
    ticket_price: int
    ticket_most: int
    draw_hours: int
    pot_extra: int
    wins_from: int
    stakes: bool
    private: bool
    movies: bool
    bet_role_id: int
    wins_channel_id: int
    lottery_channel_id: int
    lobby_channel_id: int
    lobby_message_id: int
    rooms: bool
    room_category_id: int
    room_hours: int
    room_most: int
    room_name: str
    channels: tuple[int, ...]
    off: frozenset              # Games that are turned off.
    most: dict                  # The highest bet of each game that has its own.
    no_questions: frozenset     # Categories of built-in questions that are not asked.

    @classmethod
    def read(cls, values: dict, has_coins: bool = True) -> "Config":
        """The settings, brought back into range: Doppler's own form does not check them."""
        if not has_coins:
            values = {**values, "gambling": False, "prizes": False}
        numbers = {key: max(low, min(high, values[key])) for key, (low, high) in LIMITS.items()}
        numbers["bet_max"] = max(numbers["bet_min"], numbers["bet_max"])
        numbers["bet_first"] = max(numbers["bet_min"], min(numbers["bet_max"], numbers["bet_first"]))
        for key, choices in CHOICES.items():
            if values[key] not in dict(choices):
                numbers[key] = choices[0][0]
        # One place decides what the two switches turn off, so that no game can forget to ask.
        if not values["gambling"]:
            numbers |= {"stakes": False, "private": False, "bet_role_id": 0, "pot_extra": 0, "wins_channel_id": 0}
        if not values["prizes"]:
            numbers |= {"trivia_coins": 0, "hangman_coins": 0, "counting_coins": 0}
        known = {field.name for field in fields(cls)}
        return cls(**{key: value for key, value in {
            **values, **numbers,
            "channels": tuple(ids(values["channels"])),
            "off": frozenset(game for game in GAMES if not values[f"on_{game}"]),
            "most": {game: numbers[f"most_{game}"] for game in BETTING if numbers[f"most_{game}"]},
            "no_questions": frozenset(values["no_questions"].split(",")) - {""},
        }.items() if key in known})

    def highest(self, game: str) -> int:
        return max(self.bet_min, self.most.get(game) or self.bet_max)

    def may_bet(self, member) -> bool:
        return not self.bet_role_id or any(role.id == self.bet_role_id for role in member.roles)


async def keep_habits(settings, habits: dict | None):
    """Servers that already played for coins before there was a switch go on doing so."""
    if habits is None:
        return
    values = await settings.all()
    # Horse Race is newer, so it is on without anybody having chosen that.
    if values["stakes"] or any(values[f"on_{game.id}"] for game in GAMES.values()
                               if game.kind == CASINO and game.id != "horserace"):
        await settings.set("gambling", True)
    if habits["prizes"]:
        await settings.set("prizes", True)
