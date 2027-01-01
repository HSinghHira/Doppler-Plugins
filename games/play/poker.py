"""Texas Hold'em in Discord: members sit down, and hands follow one another until one player has all chips.

Everybody sees the table. Cards are only shown to whoever holds them, in a private message that is kept up to date.
"""

import asyncio

from .. import money, scenes
from ..canvas import GOLD, WHITE
from ..errors import GameError
from ..rules import cards, poker, pokerhands
from ..screen import BLUE, GREEN, GREY, RED, Button, Menu, Screen
from .gathering import OVER, PLAY, Gathering

CHIPS = 1000        # When nobody plays for coins.
PAUSE = 9           # Seconds to look at the end of a hand.


class PokerTable(Gathering):
    game = "poker"
    most = poker.SEATS
    bot_takes = 1.6

    @property
    def turn(self):
        return self.table.turn

    def rules(self, currency):
        return (f"Each player puts in {currency.text(self.stake)}, and can leave with what they have at any time."
                if self.stake else f"Everybody starts with {CHIPS:,} chips that are worth nothing.") + \
            "\nThe blinds double every six hands. Press **My cards** in the game to see yours."

    async def begin(self):
        self.table = poker.Poker(self.rng, [self.stake or CHIPS] * len(self.people))
        self.table.deal()
        await self._remember(before=True)

    def pause(self):
        return PAUSE if self.table.over else None

    async def act(self, interaction, action, value):
        if self.phase != PLAY:
            return await self.gather(interaction, action)
        seat = self._seat(interaction.user)
        if action == "cards":
            return await self.show_cards(interaction, seat)
        if action == "leave":
            return await self.stand_up(interaction, seat)
        return await self._turn(interaction, seat, action, value)

    async def time_up(self):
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
            if person.missed >= self.missed_most:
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
        self.moved()
        if (self.table.hand, self.table.street) != street or self.table.over:
            await self.refresh_cards()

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

    async def abandon(self):
        """Pay what everybody had before this hand, or has after it."""
        for person, seat in zip(self.people, self.table.seats if self.table else [], strict=False):
            if person.bet is not None and person.bet.open:
                chips = seat.chips + (0 if self.table.over else seat.put)
                await self.bank.settle(person.bet, chips, "The bot restarted", capped=False)

    # --------------------------------------------------------------------- playing

    async def stand_up(self, interaction, seat: int):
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
        step = self.step
        allowed = self.table.raises(seat)
        if allowed is None:
            raise GameError("You cannot raise now.")

        async def typed(answer, text):
            if step != self.step or self.phase != PLAY:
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

    def holds(self, seat):
        return bool(self.table.seats[seat].cards)

    async def cards(self, seat: int) -> Screen:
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

    # --------------------------------------------------------------------- the message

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

    async def playing(self):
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
                rows.insert(0, Menu(f"raise~{self.step}", f"{word}…", tuple(options)))
        return Screen(self.game, "\n".join(lines), await self._picture(), rows,
                      f"Blinds {small:,} and {big:,}, doubled every {poker.LEVEL} hands", alt=self._alt())

    async def result(self):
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
