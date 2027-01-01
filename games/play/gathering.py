"""Games for a table full of members and bots, where everybody has cards that only they can see.

Everybody sees the table. Cards are only shown to whoever holds them, in a private message that is kept up to date.
"""

import asyncio
import time
from dataclasses import dataclass

import discord

from .. import canvas, money
from ..catalog import GAMES
from ..errors import GameError
from ..screen import BLUE, GREEN, GREY, NOBODY, Button, Screen
from .session import Session

SETUP, PLAY, OVER = "setup", "play", "over"
THINK = 40          # Seconds for a turn.
PRIVATE = 14 * 60   # Seconds that Discord lets the bot change somebody's private message.
BOTS = ("Ada", "Ben", "Cleo", "Dan", "Eve")


@dataclass
class Person:
    """Somebody at the table. Their place in the list is their seat, which stays when they leave."""

    member: object          # None for a bot.
    name: str
    bet: object = None
    missed: int = 0
    gone: bool = False
    place: int = 0          # What they finished as.
    left_with: int = 0
    peek: discord.Interaction | None = None     # Keeps their private message up to date.
    peeked: float = 0.0


class Gathering(Session):
    """`people` keep their seats for the whole game, and `table` holds its rules."""

    patient = True
    most = 6            # Seats.
    bot_takes = 2.0     # Seconds.
    missed_most = 2     # So many turns in a row without a press, and a player has to stand up.

    def __init__(self, service, key, owner, stake: int = 0, opponent=None):
        super().__init__(service, key, owner)
        self.stake, self.opponent = stake, opponent
        self.phase, self.table, self.note = SETUP, None, ""
        self.people = [self._person(owner)]
        self.until, self.ends = 0.0, 0
        self._changed = asyncio.Event()
        self.step = 0      # Goes up with everything that happens, so that the clock knows when it is late.

    @staticmethod
    def _person(member) -> Person:
        return Person(member, member.display_name)

    @property
    def players(self) -> list:
        """Members who are still at the table."""
        return [person.member for person in self.people if person.member and not person.gone]

    @property
    def busy(self):
        return self.phase == PLAY

    def invited(self):
        return [self.opponent] if self.opponent and self.phase == SETUP else []

    def _seat(self, member) -> int | None:
        return next((at for at, person in enumerate(self.people)
                     if person.member and person.member.id == member.id and not person.gone), None)

    # ---------------------------------------------------------- for the games

    @property
    def turn(self) -> int:
        """The seat that is next."""
        raise NotImplementedError

    def rules(self, currency) -> str:
        """For those who think about sitting down."""
        raise NotImplementedError

    async def begin(self):
        """Everybody has paid. Deal the cards."""
        raise NotImplementedError

    def pause(self) -> float | None:
        """Seconds to wait when it is nobody's turn."""
        return None

    async def time_up(self):
        """A bot moves, somebody was too slow, or a pause is over."""
        raise NotImplementedError

    def holds(self, seat: int) -> bool:
        """Whether there are cards to show."""
        raise NotImplementedError

    async def cards(self, seat: int) -> Screen:
        """What only this player sees."""
        raise NotImplementedError

    async def playing(self) -> Screen:
        raise NotImplementedError

    async def result(self) -> Screen:
        raise NotImplementedError

    def may_press(self, member, action):
        seat = self._seat(member)
        if self.phase == SETUP:
            if action in ("join", "leave"):
                return None
            return None if member.id == self.owner.id else "Only whoever opened this table can do that."
        if self.phase == OVER:
            return None
        if seat is None:
            return "You are not at this table. Wait for the next one, or open your own with `/game`."
        if action in ("cards", "leave"):
            return None
        return None if self.turn == seat else "It is not your turn."

    # ---------------------------------------------------------------- sitting down

    async def gather(self, interaction, action):
        """A press before or after a game."""
        if self.phase == OVER:
            if action == "again":
                return await self._reopen(interaction)
            return await self.show(interaction)
        return await self._prepare(interaction, action)

    async def _prepare(self, interaction, action):
        member = interaction.user
        seat = self._seat(member)
        if action == "join":
            if seat is not None:
                raise GameError("You are sitting at this table already.")
            if len(self.people) >= self.most:
                raise GameError("All seats are taken.")
            await self.service.may_start(member, self.game, self)
            if self.stake:
                await self.bank.check(member, self.game, self.stake, await self.service.config())
            self.people.append(self._person(member))
        elif action == "leave":
            if seat is None:
                raise GameError("You are not sitting at this table.")
            del self.people[seat]
            if not self.players:
                self.note, self.closed = "Everybody left.", True
                self.service.forget(self)
                screen = await self._setup()
                screen.rows = []
                return await self.show(interaction, screen)
            self.owner = self.players[0]
        elif action == "bot":
            if self.stake:
                raise GameError("Bots have no coins.")
            if len(self.people) >= self.most:
                raise GameError("All seats are taken.")
            taken = {person.name for person in self.people}
            self.people.append(Person(None, next(f"Bot {name}" for name in BOTS if f"Bot {name}" not in taken)))
        elif action == "nobot":
            bots = [person for person in self.people if person.member is None]
            if bots:
                self.people.remove(bots[-1])
        elif action == "start":
            return await self._start(interaction)
        return await self.show(interaction)

    async def _start(self, interaction):
        if len(self.people) < 2:
            raise GameError("At least two players are needed." + ("" if self.stake else " You can add a bot."))
        if self.stake and not (await self.service.config()).stakes:
            raise GameError("Members cannot play each other for coins any more.")
        for person in list(self.people):
            if person.member is None:
                continue
            try:
                await self.service.may_start(person.member, self.game, self)
                if self.stake:
                    person.bet = await self.bank.open(person.member, self.game, self.stake)
            except GameError as error:
                # Whoever cannot pay holds nobody else up, but all others decide again whether they start.
                await self._pay_back("The game did not start")
                self.people.remove(person)
                if not self.players:
                    self.people = [person]
                    raise
                self.owner = self.players[0]
                self.note = f"{money.plain(person.name)} stood up: {error.message}"
                return await self.show(interaction)
            except BaseException:
                await self._pay_back("Something went wrong")
                raise
        try:
            for member in self.players:
                self.service.note_start(member)
            self.phase, self.note = PLAY, ""
            await self.begin()
            self.moved()
            await self.show(interaction)
        except BaseException:
            self.phase = SETUP
            await self._pay_back("Something went wrong")
            raise
        self.start_task(self._run())

    async def _pay_back(self, why: str):
        for person in self.people:
            if person.bet is not None:
                await self.bank.refund(person.bet, why)
                person.bet = None

    async def _reopen(self, interaction):
        """The same table once more, for whoever wants to."""
        self.owner = interaction.user
        self.phase, self.table, self.note, self.opponent = SETUP, None, "", None
        bots = [Person(None, person.name) for person in self.people if person.member is None]
        self.people = [self._person(interaction.user), *bots]
        return await self.show(interaction)

    # -------------------------------------------------------------------- the clock

    def moved(self):
        """Something happened, so the clock starts again."""
        self.step += 1
        self.until, self.ends = time.monotonic() + THINK, int(time.time()) + THINK
        self._changed.set()

    def _wait(self) -> float:
        if (pause := self.pause()) is not None:
            return pause
        if self.people[self.turn].member is None:
            return self.bot_takes
        return max(0.0, self.until - time.monotonic())

    async def _run(self):
        """Bots, players who do not react, and the next hand."""
        while self.phase == PLAY:
            step = self.step
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), self._wait())
                continue
            except TimeoutError:
                pass
            async with self.lock:
                if self.phase != PLAY or step != self.step:
                    continue
                self.touched = time.monotonic()
                await self.time_up()

    async def expire(self):
        if self.phase != PLAY:
            async with self.lock:
                if self.phase == SETUP:
                    self.note = "Nobody started the game."
            await self.close()

    # ------------------------------------------------------------------ private cards

    async def show_cards(self, interaction, seat: int):
        person = self.people[seat]
        if not self.holds(seat):
            raise GameError("You have no cards right now.")
        view, file = (await self.cards(seat)).view(self.key, self.service.logos.ready)
        await interaction.response.send_message(view=view, file=file, ephemeral=True, allowed_mentions=NOBODY)
        person.peek, person.peeked = interaction, time.monotonic()

    async def refresh_cards(self, seats=None):
        """Bring the private messages up to date. Whoever closed theirs opens it again with the button."""
        async def refresh(seat: int, person: Person):
            try:
                view, file = (await self.cards(seat)).view(self.key, self.service.logos.ready)
                await person.peek.edit_original_response(view=view, attachments=[file] if file else [],
                                                         allowed_mentions=NOBODY)
            except (discord.HTTPException, OSError, TimeoutError):
                person.peek = None

        now = time.monotonic()
        await asyncio.gather(*(refresh(seat, person) for seat, person in enumerate(self.people)
                               if person.peek and not person.gone and now - person.peeked < PRIVATE
                               and self.holds(seat) and (seats is None or seat in seats)))

    # --------------------------------------------------------------------- the message

    async def screen(self):
        return await {SETUP: self._setup, PLAY: self.playing, OVER: self.result}[self.phase]()

    async def _setup(self):
        currency, lines = await self.service.currency(), []
        if self.opponent:
            lines.append(f"{self.opponent.mention}, {money.plain(self.owner.display_name)} wants to play with you!")
        lines.append(self.rules(currency) + "\n")
        seats = [f"{'🤖' if person.member is None else '👤'} **{money.plain(person.name)}**" for person in self.people]
        lines += [*seats, *["▫️ Free seat"] * (self.most - len(seats))]
        full = len(self.people) >= self.most
        rows = [[Button("join", "Sit down", GREEN, "🪑", off=full), Button("leave", "Stand up", GREY),
                 Button("start", "Start", BLUE, "▶️", off=len(self.people) < 2)]]
        if not self.stake:
            bots = any(person.member is None for person in self.people)
            rows.append([Button("bot", "Add a bot", GREY, "🤖", off=full),
                         Button("nobot", "Remove a bot", GREY, off=not bots)])
        return Screen(self.game, "\n".join(lines), await asyncio.to_thread(canvas.file, f"covers/{self.game}"), rows,
                      self.note, alt=f"A table for {GAMES[self.game].name} with free seats")
