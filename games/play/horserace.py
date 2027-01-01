"""Horse Race in Discord. Everybody in the channel can join before the start."""

import asyncio
from dataclasses import dataclass

from .. import money, scenes
from ..errors import GameError
from ..pictures import times
from ..rules import horserace
from ..screen import GREEN, Button, Menu, Screen
from .table import BET, MOVIE, OVER, PLAY, Table

MOST = 30       # Members in one race.
PLACES = ("1st", "2nd", "3rd", "4th", "5th", "6th")


@dataclass
class Rider:
    member: object
    horse: int
    stake: int          # What they agreed to.
    bet: object = None
    paid: int = 0


class HorseTable(Table):
    game = "horserace"

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.race: horserace.Race | None = None
        self.riders: dict[int, Rider] = {}
        self.field: list[Rider] = []        # Those in the last race.
        self.ways: list[list[float]] = []
        self.note, self._changes = "", 0

    async def prepare(self, stake):
        await super().prepare(stake)
        self._next()

    async def restart(self):
        self._next()

    def _next(self):
        self.race, self.riders, self.note = horserace.Race(self.rng, self.service.edge), {}, ""

    def _ready(self) -> list[Rider]:
        """Whoever chose a horse for what a bet costs now. Nobody pays more than they agreed to."""
        return [rider for rider in self.riders.values() if rider.stake == self.stake]

    def ready(self):
        return bool(self._ready())

    def play_label(self):
        return "Start the race" if self.ready() else "Choose a horse first"

    # ------------------------------------------------------------------- presses

    def may_press(self, member, action):
        if not self.private and (self.phase == BET and action == "horse" or self.phase == OVER and action == "table"):
            return None
        return super().may_press(member, action)

    async def act(self, interaction, action, value):
        config = await self.service.config()
        if self.phase in (PLAY, MOVIE) or self.free is config.gambling:
            return await super().act(interaction, action, value)
        if self.phase == OVER and action == "table":
            self.owner = interaction.user
            self._next()
        elif self.phase == BET and action == "horse":
            await self._choose(interaction.user, value, config)
            return await self.show(interaction)
        elif self.phase == OVER:
            return await self.show(interaction)
        return await super().act(interaction, action, value)

    async def _choose(self, member, value: str, config):
        self._changes += 1
        if value == "none":
            self.riders.pop(member.id, None)
            return
        if value not in map(str, range(horserace.HORSES)):
            raise GameError("There is no such horse.")
        if member.id not in self.riders and len(self.riders) >= MOST:
            raise GameError(f"Up to {MOST} members can take part.")
        if not self.free:
            await self.bank.check(member, self.game, self.stake, config)
            have = await self.service.economy.balance(member)
            if have < self.stake:
                raise GameError(f"You only have {(await self.service.currency()).text(have)}.")
        self.riders[member.id] = Rider(member, int(value), self.stake)

    # ------------------------------------------------------------------- the race

    async def play(self, interaction):
        """Take all bets, and settle them before anybody sees the race."""
        if not self.ready():
            raise GameError("Choose a horse first.")
        self.field, self.note, problem, left = [], "", None, []
        self.phase = PLAY
        try:
            for rider in self._ready():
                try:
                    await self.service.may_start(rider.member, self.game, self)
                    rider.bet = await self.bank.open(rider.member, self.game, self.stake)
                    self.field.append(rider)
                except GameError as error:
                    problem = error
                    left.append(f"{money.plain(rider.member.display_name)} could not take part: {error.message}")
            if not self.field:
                raise problem
            self.note = "\n".join(left[:3])
            self.race.run()
            self.ways = horserace.ways(self.race.order, self.rng)
            winner = self.race.names[self.race.order[0]]
            for rider in self.field:
                self.service.note_start(rider.member)
                detail = f"{self._horse(rider)} came {self._place(rider)}" + ("" if self._won(rider) else
                                                                             f", {winner} won")
                rider.paid = await self.bank.settle(
                    rider.bet, self.stake * self.race.worth(rider.horse) // 100, detail)
        except BaseException:
            await self._pay_back("Something went wrong")
            self.field, self.phase = [], BET
            raise
        self.phase = OVER
        await self.reveal(interaction, lambda: scenes.horse_movie(self.race, self.ways), "Six horses are running")

    async def _pay_back(self, why: str):
        for rider in self.riders.values():
            if rider.bet is not None:
                await self.bank.refund(rider.bet, why)

    async def leave(self):
        """A race is never waiting for anybody."""

    async def abandon(self):
        await self._pay_back("The bot restarted")

    async def tell(self):
        if self.free:
            return
        for rider in self.field:
            if self._won(rider):
                await self.service.celebrate(rider.member, self.game, rider.paid, rider.bet.stake,
                                             f"{self._horse(rider)} came first")

    # --------------------------------------------------------------------- words

    def _won(self, rider: Rider) -> bool:
        return rider.horse == self.race.order[0]

    def _horse(self, rider: Rider) -> str:
        return self.race.names[rider.horse]

    def _place(self, rider: Rider) -> str:
        return PLACES[self.race.order.index(rider.horse)]

    def head(self, currency, words=""):
        count = len(self.field)
        return f"🏁 They are off! {count} member{'s' * (count != 1)} hope{'s' * (count == 1)} for their horse."

    def options(self):
        # With another number each time, Discord lets members choose the same horse again.
        return [Menu(f"horse~{self._changes}", "Choose your horse…", (
            *((str(horse), f"{horse + 1} · {name}",
               f"{'Wins with' if self.free else 'Pays'} {times(self.race.pays(horse))}")
              for horse, name in enumerate(self.race.names)),
            ("none", "No horse", "Do not take part")))]

    async def choosing(self):
        screen = await super().choosing()
        counts = [0] * horserace.HORSES
        for rider in self._ready():
            counts[rider.horse] += 1
        screen.picture = await asyncio.to_thread(scenes.horses, self.race, counts)
        screen.alt = "; ".join(f"{horse + 1} {name}, {times(self.race.pays(horse))}"
                               for horse, name in enumerate(self.race.names))
        return screen

    async def summary(self, currency):
        lines = [] if self.free else [f"Each bet: {currency.text(self.stake)}"]
        ready = self._ready()
        lines += [f"🏇 {money.plain(rider.member.display_name)}: **{self._horse(rider)}**" for rider in ready[:10]]
        if len(ready) > 10:
            lines.append(f"and {len(ready) - 10} more")
        if again := len(self.riders) - len(ready):
            lines.append(f"-# The bet has changed, so {again} of you have to choose again.")
        return "\n".join(lines) or "Nobody has chosen a horse yet."

    def again(self, currency):
        return [[Button("table", "Next race", GREEN, "🔁")]]

    async def result(self):
        race, currency = self.race, await self.service.currency()
        names = [f"**{race.names[horse]}**" for horse in race.order[:3]]
        lines = [f"🏁 {names[0]} wins, ahead of {names[1]} and {names[2]}.", *([self.note] if self.note else [])]
        for rider in sorted(self.field, key=lambda rider: -rider.paid)[:10]:
            name = f"**{money.plain(rider.member.display_name)}**"
            if not self._won(rider):
                lost = "" if self.free else f" and loses {currency.text(rider.bet.stake)}"
                lines.append(f"{name} had {self._horse(rider)}, which came {self._place(rider)}{lost}.")
            elif self.free:
                lines.append(f"🎉 {name} wins with **{times(race.pays(rider.horse))}**!")
            else:
                lines.append(f"🎉 {name} wins {currency.text(rider.paid - rider.bet.stake)}!")
        if len(self.field) > 10:
            lines.append(f"and {len(self.field) - 10} more")
        picture = await asyncio.to_thread(scenes.horse_finish, race, self.ways)
        return Screen(self.game, "\n".join(lines), picture,
                      alt="In this order: " + ", ".join(race.names[horse] for horse in race.order))
