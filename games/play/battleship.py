"""Battleship in Discord: choose a column and a row, and see your own ships in private."""

import asyncio

from .. import money, scenes
from ..errors import GameError
from ..rules import battleship as sea
from ..screen import BLUE, GREEN, GREY, NOBODY, RED, Button, Menu, Screen
from .duel import PLAY, Duel


class BattleshipDuel(Duel):
    game = "battleship"
    level = "medium"

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.first, self.turn = 0, 0
        self.seas: list[sea.Sea] = []           # Each player's own ships.
        self.column: int | None = None
        self.said: list[str] = []

    def options(self):
        if self.opponent or self.stake:
            return []
        return [Menu("level", "How good is the bot?", tuple((key, f"Bot: {name}", "") for key, name in
                                                          sea.LEVELS.items()), self.level)]

    async def choose(self, action, value):
        if value in sea.LEVELS:
            self.level = value

    def begin(self):
        self.seas = [sea.Sea(sea.arrange(self.rng)) for _ in range(2)]
        self.turn = 0 if self.against_bot else self.first
        self.first, self.column, self.said = 1 - self.first, None, []

    def slow(self):
        return self.turn

    def may_press(self, member, action):
        if problem := super().may_press(member, action):
            return problem
        if self.phase == PLAY and action not in ("resign", "fleet", "shuffle") and self.side(member) != self.turn:
            return "It is not your turn."
        return None

    def detail(self):
        return f"{len(self.seas[1].sunk)} to {len(self.seas[0].sunk)} ships sunk"

    @property
    def _started(self) -> bool:
        return any(other.shots for other in self.seas)

    # ------------------------------------------------------------------- shooting

    async def move(self, interaction, action, value):
        side = self.side(interaction.user)
        if action == "resign":
            await self.end(1 - side, f"{self.name(side)} gave up.")
            return await self.show(interaction)
        if action in ("fleet", "shuffle"):
            return await self._fleet(interaction, side, action == "shuffle")
        if action == "type":
            shots = sum(len(other.shots) for other in self.seas)

            async def typed(answer, text):
                if self.phase != PLAY or shots != sum(len(other.shots) for other in self.seas):
                    raise GameError("You have shot already.")
                place = sea.read(text)
                if place is None:
                    raise GameError("Write a field from A1 to H8.")
                await self._shoot(place)
                await self.show(answer)

            return await interaction.response.send_modal(self.ask("Shoot", "Which field?", typed, hint="C5", most=5))
        number = int(action[1:]) if action[1:].isdigit() else -1
        if action[:1] == "x" and number < sea.SIZE:
            self.column = number
        elif action[:1] == "y" and number < sea.SIZE and self.column is not None:
            await self._shoot(number * sea.SIZE + self.column)
        else:
            raise GameError("Choose a column first.")
        return await self.show(interaction)

    async def _shoot(self, place: int):
        if place in self.seas[1 - self.turn].shots:
            raise GameError(f"{sea.name(place)} was shot at already.")
        side = self.turn
        self.column, self.said = None, [self._fire(place)]
        if self.against_bot and self.turn != side and not self._won():
            while self.turn == 1 and not self._won():
                self.said.append(self._fire(await asyncio.to_thread(self.seas[0].aim, self.level, self.rng)))
        if (winner := self._won()) is not None:
            await self.end(winner, "")

    def _won(self) -> int | None:
        return next((1 - side for side, own in enumerate(self.seas) if own.over), None)

    def _fire(self, place: int) -> str:
        """One shot by whoever's turn it is, in words. After a miss, the other one is next."""
        side, other = self.turn, 1 - self.turn
        hit, ship = self.seas[other].fire(place)
        if not hit:
            self.turn = other
        words = f"🌊 {self.name(side)} misses at {sea.name(place)}." if not hit else \
            f"💥 {self.name(side)} hits at {sea.name(place)}" + (
                f" and sinks a ship with {len(ship)} fields!" if ship else ".")
        return words

    async def _fleet(self, interaction, side: int, again: bool):
        """Only for the player. The places can change until somebody shoots."""
        if again and self._started:
            raise GameError("The first shot has been fired, so your ships stay where they are.")
        if again:
            self.seas[side] = sea.Sea(sea.arrange(self.rng))
        rows = [] if self._started else [[Button("shuffle", "Other places", GREY, "🔀")]]
        screen = Screen(self.game, "Your ships. Nobody else can see this.",
                        await asyncio.to_thread(scenes.fleet, self.seas[side]), rows,
                        "" if self._started else "You can move them until the first shot",
                        alt="Your ships: " + ", ".join(f"{sea.name(ship[0])} to {sea.name(ship[-1])}"
                                                       for ship in self.seas[side].fleet))
        view, file = await self._render(screen)
        if again:
            await interaction.response.edit_message(view=view, attachments=[file], allowed_mentions=NOBODY)
            if self.against_bot:
                await self.update()     # There, the ships are also in the message for everybody.
            return
        await interaction.response.send_message(view=view, file=file, ephemeral=True, allowed_mentions=NOBODY)

    # ---------------------------------------------------------------- the message

    async def playing(self):
        target = self.seas[1 - self.turn]
        over = self.phase != PLAY
        names = [money.plain(player.display_name) if player else "The bot" for player in self.players]
        picture = await asyncio.to_thread(
            scenes.battleship, self.seas, names, None if over else 1 - self.turn, self.column,
            [over or self.against_bot, over])
        free = [place for place in range(sea.SIZE * sea.SIZE) if place not in target.shots]
        columns = [Button(f"x{at}", sea.LETTERS[at], BLUE if at == self.column else GREY,
                          off=all(place % sea.SIZE != at for place in free)) for at in range(sea.SIZE)]
        rows = [Button(f"y{at}", str(at + 1), GREEN if self.column is not None else GREY,
                       off=self.column is None or at * sea.SIZE + self.column not in free) for at in range(sea.SIZE)]
        lines = self.said[-4:]
        hint = "Choose a column, then a row." if self.column is None else \
            f"Column {sea.LETTERS[self.column]}. Which row?"
        lines.append(f"{self.name(self.turn)} is next. {hint}")
        alt = ". ".join(f"{name} has {len(own.fleet) - len(own.sunk)} ships left and was hit at "
                        + (", ".join(sea.name(place) for place in own.shots if own.ship(place)) or "no field")
                        for name, own in zip(names, self.seas, strict=True))
        return Screen(self.game, "\n".join(lines), picture, [
            columns[:5], columns[5:], rows[:5], rows[5:],
            [Button("type", "Type a field", GREY, "⌨️"), Button("fleet", "My ships", BLUE, "🚢"),
             Button("resign", "Give up", RED, "🏳️")]], alt=alt)
