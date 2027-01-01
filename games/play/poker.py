"""Texas Hold'em in Discord: members sit down, and hands follow one another until one player has all chips.

Everybody sees the table. Cards are only shown to whoever holds them, in a private message that is kept up to date.
"""

import asyncio
import time
from dataclasses import dataclass

import discord

from .. import canvas, money, scenes
from ..canvas import GOLD, WHITE
from ..errors import GameError
from ..rules import cards, poker, pokerhands
from ..screen import BLUE, GREEN, GREY, NOBODY, RED, Button, Menu, Screen
from .session import Session

SETUP, PLAY, OVER = "setup", "play", "over"
CHIPS = 1000        # When nobody plays for coins.
THINK = 40          # Seconds for a turn.
PAUSE = 9           # Seconds to look at the end of a hand.
BOT = 1.6           # Seconds a bot takes.
MISSED = 2          # So many turns in a row without a press, and a player has to stand up.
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


class PokerTable(Session):
    game = "poker"
    patient = True

    def __init__(self, service, key, owner, stake: int = 0, opponent=None):
        super().__init__(service, key, owner)
        self.stake, self.opponent = stake, opponent
        self.phase, self.table, self.note = SETUP, None, ""
        self.people = [self._person(owner)]
        self.until, self.ends = 0.0, 0
        self._changed = asyncio.Event()
        self._step = 0      # Goes up with everything that happens, so that the clock knows when it is late.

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

    def may_press(self, member, action):
        seat = self._seat(member)
        if self.phase == SETUP:
            if action in ("join", "leave"):
                return None
            return None if member.id == self.owner.id else "Only whoever opened this table can do that."
        if self.phase == OVER:
            return None
        if seat is None:
            return "You are not at this table. Wait for the next one, or open your own with `/game poker`."
        if action in ("cards", "leave"):
            return None
        return None if self.table.turn == seat else "It is not your turn."

    async def act(self, interaction, action, value):
        if self.phase == SETUP:
            return await self._prepare(interaction, action)
        if self.phase == OVER:
            if action == "again":
                return await self._reopen(interaction)
            return await self.show(interaction)
        seat = self._seat(interaction.user)
        if action == "cards":
            return await self._show_cards(interaction, seat)
        if action == "leave":
            return await self._stand_up(interaction, seat)
        return await self._turn(interaction, seat, action, value)

    # ---------------------------------------------------------------- sitting down

    async def _prepare(self, interaction, action):
        member = interaction.user
        seat = self._seat(member)
        if action == "join":
            if seat is not None:
                raise GameError("You are sitting at this table already.")
            if len(self.people) >= poker.SEATS:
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
            if len(self.people) >= poker.SEATS:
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
            self.table = poker.Poker(self.rng, [self.stake or CHIPS] * len(self.people))
            self.phase, self.note = PLAY, ""
            self.table.deal()
            await self._remember(before=True)
            self._moved()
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

    def _moved(self):
        """Something happened, so the clock starts again."""
        self._step += 1
        self.until, self.ends = time.monotonic() + THINK, int(time.time()) + THINK
        self._changed.set()

    def _wait(self) -> float:
        if self.table.over:
            return PAUSE
        if self.people[self.table.turn].member is None:
            return BOT
        return max(0.0, self.until - time.monotonic())

    async def _run(self):
        """Bots, players who do not react, and the next hand."""
        while self.phase == PLAY:
            step = self._step
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), self._wait())
                continue
            except TimeoutError:
                pass
            async with self.lock:
                if self.phase != PLAY or step != self._step:
                    continue
                self.touched = time.monotonic()
                await self._time_up()

    async def _time_up(self):
        table = self.table
        street = (table.hand, table.street)
        if table.over:
            await self._next_hand()
        elif self.people[table.turn].member is None:
            decision = await asyncio.to_thread(table.think)
            if decision == "fold":
                table.fold()
            elif decision == "call":
                table.call()
            else:
                table.bet(decision)
        else:
            person = self.people[table.turn]
            person.missed += 1
            if person.missed >= MISSED:
                self.note = f"{money.plain(person.name)} did not react and had to stand up."
                await self._leave(table.turn)
            elif table.to_call(table.turn):
                table.fold()
            else:
                table.call()
        await self._after(street)
        await self.update()

    async def _after(self, street):
        """After every move: pay those who left, and start the clock again."""
        if self.phase != PLAY:
            return
        if self.table.over and self.table.won:
            await self._remember()
        self._moved()
        if (self.table.hand, self.table.street) != street or self.table.over:
            await self._refresh_cards()

    async def _remember(self, before: bool = False):
        """Write down what everybody has, so that it can be paid if the bot stops. Only between two hands."""
        seats = self.table.seats
        held = {person.bet.id: seat.chips + (seat.put if before else 0)
                for person, seat in zip(self.people, seats, strict=True) if person.bet is not None and person.bet.open}
        if held:
            await self.store.worth(held)
        for at, person in enumerate(self.people):
            if person.gone and person.bet is not None and person.bet.open and self.table.over:
                await self._cash_out(at, "Left the table")

    async def _next_hand(self):
        table = self.table
        # Whoever has no chips left is out. Several at once share their place.
        out = [at for at, person in enumerate(self.people) if not person.gone and not table.seats[at].chips]
        left = len([person for person in self.people if not person.gone]) - len(out)
        for at in out:
            self.people[at].gone, self.people[at].place = True, left + 1
            table.seats[at].gone = True
            await self._cash_out(at, f"Finished as number {left + 1}")
        if len(table.able()) < 2 or not self.players:
            return await self._finish()
        self.note = ""
        table.deal()
        return None

    async def _cash_out(self, at: int, detail: str):
        """Pay somebody their chips, and count the game."""
        person, chips = self.people[at], self.table.seats[at].chips
        person.left_with = chips
        if person.member is None:
            return
        detail = f"{detail}, after {self.table.hand} hands against {len(self.people) - 1}"
        if person.bet is not None:
            await self.bank.settle(person.bet, chips, detail, capped=False)
        else:
            won = person.place == 1
            await self.store.add(person.member.id, self.game, "won" if won else "lost", detail)
            await self.store.count(person.member.id, self.game, won=won, lost=not won)

    async def _leave(self, at: int):
        person, table = self.people[at], self.table
        person.place = sum(not other.gone for other in self.people)
        person.gone = True
        if self.players:
            self.owner = self.players[0]
        table.leave(at)
        if person.bet is None:
            await self._cash_out(at, "Left the table")
        elif table.over:
            await self._remember()
        if not self.players or table.over and len(table.able()) < 2:
            # Nobody is left to play against. Finish the hand first when somebody is all in.
            while not table.over:
                table.call()
            await self._remember()
            await self._finish()

    async def _finish(self):
        """One player is left, or only bots."""
        self.phase = OVER
        left = [at for at, person in enumerate(self.people) if not person.gone]
        for place, at in enumerate(sorted(left, key=lambda at: -self.table.seats[at].chips), start=1):
            self.people[at].gone, self.people[at].place = True, place
            await self._cash_out(at, "Won the table")
        self._changed.set()

    async def expire(self):
        if self.phase != PLAY:
            async with self.lock:
                if self.phase == SETUP:
                    self.note = "Nobody started the game."
            await self.close()

    async def abandon(self):
        """Pay what everybody had before this hand, or has after it."""
        for person, seat in zip(self.people, self.table.seats if self.table else [], strict=False):
            if person.bet is not None and person.bet.open:
                chips = seat.chips + (0 if self.table.over else seat.put)
                await self.bank.settle(person.bet, chips, "The bot restarted", capped=False)

    # --------------------------------------------------------------------- playing

    async def _stand_up(self, interaction, seat: int):
        table = self.table
        street = (table.hand, table.street)
        self.note = f"{money.plain(self.people[seat].name)} left the table."
        await self._leave(seat)
        await self._after(street)
        return await self.show(interaction)

    async def _turn(self, interaction, seat: int, action: str, value: str):
        table, person = self.table, self.people[seat]
        street, allowed = (table.hand, table.street), table.raises(seat)
        if action == "raise" and value == "own":
            return await self._ask_raise(interaction, seat)
        if action == "fold":
            table.fold()
        elif action == "call":
            table.call()
        elif action == "raise":
            if allowed is None:
                raise GameError("You cannot raise now.")
            if value not in (sizes := self._sizes(seat)):
                raise GameError("Choose how much.")
            table.bet(sizes[value][1])
        else:
            raise GameError("That is not possible now.")
        person.missed, self.note = 0, ""
        await self._after(street)
        return await self.show(interaction)

    async def _ask_raise(self, interaction, seat: int):
        step = self._step
        allowed = self.table.raises(seat)
        if allowed is None:
            raise GameError("You cannot raise now.")

        async def typed(answer, text):
            if step != self._step or self.phase != PLAY:
                raise GameError("The time for that was over.")
            low, high = self.table.raises(seat)
            total = money.amount(text, high, high)
            if total < low:
                raise GameError(f"The lowest is {low:,}.")
            street = (self.table.hand, self.table.street)
            self.table.bet(total)
            self.people[seat].missed, self.note = 0, ""
            await self._after(street)
            await self.show(answer)

        return await interaction.response.send_modal(self.ask(
            "Raise", "To how much in this round?", typed, hint=f"{allowed[0]:,} to {allowed[1]:,}", most=15))

    def _sizes(self, seat: int) -> dict[str, tuple[str, int]]:
        """Usual amounts to raise to, without those that are not possible."""
        table, allowed = self.table, self.table.raises(seat)
        if allowed is None:
            return {}
        low, high = allowed
        full = table.pot + table.to_call(seat)
        found = {"low": ("The lowest", low), "half": ("Half the pot", table.highest + full // 2),
                 "pot": ("The whole pot", table.highest + full), "all": ("All in", high)}
        return {key: (name, total) for key, (name, total) in found.items()
                if key == "all" or low <= total < high}

    # ------------------------------------------------------------------ private cards

    async def _cards(self, seat: int) -> Screen:
        table, mine = self.table, self.table.seats[seat]
        known = mine.cards + table.board
        words = pokerhands.name(known) if len(known) >= 5 else \
            "A pair" if cards.rank(known[0]) == cards.rank(known[1]) else "Two cards"
        state = [("To call", f"{table.to_call(seat):,}", WHITE)] if not table.over and not mine.folded else \
            [("This hand", "Folded" if mine.folded else "Over", WHITE)]
        facts = [("You have", words, GOLD), ("Your chips", f"{mine.chips:,}", WHITE), *state]
        names = " ".join(map(cards.name, mine.cards))
        picture = await asyncio.to_thread(scenes.poker_hand, mine.cards, facts)
        return Screen(self.game, f"Your cards in hand {table.hand}", picture,
                      below="Only you can see this. It changes with every hand while you play",
                      alt=f"Your cards: {names}")

    async def _show_cards(self, interaction, seat: int):
        person = self.people[seat]
        if not self.table.seats[seat].cards:
            raise GameError("You have no cards right now.")
        view, file = (await self._cards(seat)).view(self.key, self.service.logos.ready)
        await interaction.response.send_message(view=view, file=file, ephemeral=True, allowed_mentions=NOBODY)
        person.peek, person.peeked = interaction, time.monotonic()

    async def _refresh_cards(self):
        """Bring the private messages up to date. Whoever closed theirs opens it again with the button."""
        async def refresh(seat: int, person: Person):
            try:
                view, file = (await self._cards(seat)).view(self.key, self.service.logos.ready)
                await person.peek.edit_original_response(view=view, attachments=[file], allowed_mentions=NOBODY)
            except (discord.HTTPException, OSError, TimeoutError):
                person.peek = None

        now = time.monotonic()
        await asyncio.gather(*(refresh(seat, person) for seat, person in enumerate(self.people)
                               if person.peek and not person.gone and now - person.peeked < PRIVATE
                               and self.table.seats[seat].cards))

    # --------------------------------------------------------------------- the message

    async def screen(self):
        return await {SETUP: self._setup, PLAY: self._playing, OVER: self._result}[self.phase]()

    async def _setup(self):
        currency, lines = await self.service.currency(), []
        if self.opponent:
            lines.append(f"{self.opponent.mention}, {money.plain(self.owner.display_name)} wants to play with you!")
        lines.append(f"Each player puts in {currency.text(self.stake)}, and can leave with what they have at any time."
                     if self.stake else f"Everybody starts with {CHIPS:,} chips that are worth nothing.")
        lines.append("The blinds double every six hands. Press **My cards** in the game to see yours.\n")
        seats = [f"{'🤖' if person.member is None else '👤'} **{money.plain(person.name)}**" for person in self.people]
        lines += [*seats, *["▫️ Free seat"] * (poker.SEATS - len(seats))]
        full = len(self.people) >= poker.SEATS
        rows = [[Button("join", "Sit down", GREEN, "🪑", off=full), Button("leave", "Stand up", GREY),
                 Button("start", "Start", BLUE, "▶️", off=len(self.people) < 2)]]
        if not self.stake:
            bots = any(person.member is None for person in self.people)
            rows.append([Button("bot", "Add a bot", GREY, "🤖", off=full),
                         Button("nobot", "Remove a bot", GREY, off=not bots)])
        return Screen(self.game, "\n".join(lines), await asyncio.to_thread(canvas.file, "covers/poker"), rows,
                      self.note, alt="A poker table with free seats")

    async def _picture(self):
        table = self.table
        seats = []
        for at, (person, seat) in enumerate(zip(self.people, table.seats, strict=True)):
            shown = seat.cards if at in table.shown else [None] * len(seat.cards)
            won = table.won.get(at, 0) if table.over else 0
            out = person.gone and person.place != 1 and not (seat.all_in and not table.over)
            gone = "left" if seat.chips else "out"
            seats.append({
                "name": person.name, "chips": f"{seat.chips:,}",
                "bet": f"{seat.bet:,}" if seat.bet and not table.over else "",
                "cards": [] if out and at not in table.shown else shown, "dull": seat.folded or out,
                "said": f"wins {won:,}" if won else gone if out else seat.said, "won": bool(won),
                "next": table.turn == at, "dealer": table.button == at,
            })
        pot = sum(table.won.values()) if table.over else table.pot
        words = f"Hand {table.hand} · {'Over' if table.over else poker.STREETS[table.street]}"
        return await asyncio.to_thread(scenes.poker, seats, list(table.board), f"Pot: {pot:,}", words)

    def _alt(self) -> str:
        board = " ".join(map(cards.name, self.table.board)) or "no cards yet"
        chips = ", ".join(f"{person.name} {seat.chips:,}" for person, seat in zip(
            self.people, self.table.seats, strict=True) if not person.gone)
        return f"On the table: {board}. Chips: {chips}"

    def _winners(self) -> str:
        """Who got the pot, and with what."""
        table, lines = self.table, []
        for at, amount in sorted(table.won.items(), key=lambda item: -item[1]):
            hand = ""
            if at in table.shown:
                hand = f" with **{pokerhands.name(table.seats[at].cards + table.board).lower()}**"
            lines.append(f"🏆 **{money.plain(self.people[at].name)}** gets {amount:,}{hand}.")
        return "\n".join(lines)

    async def _playing(self):
        table = self.table
        lines = [self.note] if self.note else []
        small, big = table.blinds
        always = [Button("cards", "My cards", BLUE, "🎴"), Button("leave", "Leave the table", RED, "🚪")]
        if table.over:
            return Screen(self.game, "\n".join([*lines, self._winners(), "-# The next hand starts in a moment."]),
                          await self._picture(), [always], alt=self._alt())
        person, seat = self.people[table.turn], table.turn
        rows, price = [always], table.to_call(seat)
        if person.member is None:
            lines.append(f"**{person.name}** is thinking…")
        else:
            lines.append(f"{person.member.mention}, it is your turn. ⏳ <t:{self.ends}:R>")
            label = "Check" if not price else f"All in with {price:,}" if price == table.seats[seat].chips else \
                f"Call {price:,}"
            rows = [[Button("call", label, GREEN, "✋" if not price else "✅"), Button("fold", "Fold", GREY, "🏳️"),
                     *always]]
            if sizes := self._sizes(seat):
                word = "Raise" if table.highest else "Bet"
                options = [(key, f"{word} {total:,}", name) for key, (name, total) in sizes.items()]
                if len(sizes) > 1:
                    options.append(("own", "Another amount…", ""))
                rows.insert(0, Menu(f"raise~{self._step}", f"{word}…", tuple(options)))
        return Screen(self.game, "\n".join(lines), await self._picture(), rows,
                      f"Blinds {small:,} and {big:,}, doubled every {poker.LEVEL} hands", alt=self._alt())

    async def _result(self):
        currency = await self.service.currency()
        lines = [self.note] if self.note else []
        lines.append(f"**The game is over** after {self.table.hand} hand{'s' * (self.table.hand != 1)}.")
        for person in sorted(self.people, key=lambda person: person.place):
            sign = {1: "🥇", 2: "🥈", 3: "🥉"}.get(person.place, f"**#{person.place}**")
            line = f"{sign} {money.plain(person.name)}"
            if self.stake:
                line += f" leaves with {currency.text(person.left_with)}"
            lines.append(line)
        return Screen(self.game, "\n".join(lines), await self._picture(),
                      [[Button("again", "New table", GREEN, "🔁")]], alt=self._alt())
