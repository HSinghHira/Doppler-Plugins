"""Colour Clash in Discord. Cards are played from a private message, and everybody sees the table."""

import asyncio
import time
from collections import deque

from .. import money, scenes
from ..errors import GameError
from ..rules import colourclash as clash
from ..screen import BLUE, GREEN, GREY, NOBODY, RED, Button, Menu, Screen
from .gathering import OVER, PLAY, Gathering

MOVE_ON = 12 * 60       # Seconds after which the table gets a new message, before Discord stops changing the old one.


class ClashTable(Gathering):
    game = "colourclash"
    most = clash.SEATS

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.said: deque[str] = deque(maxlen=3)
        self.shown_at = 0.0

    @property
    def turn(self):
        return self.table.turn

    def rules(self, currency):
        return (f"Each player puts in {currency.text(self.stake)}, and the winner takes it all.\n" if self.stake else
                "") + "Play a card with the same colour or the same sign, or draw one. Whoever has no cards left " \
                      "wins. Press **My cards** in the game to see and play yours."

    async def begin(self):
        self.said.clear()
        self.table = clash.Clash(self.rng, len(self.people))

    def holds(self, seat):
        return self.table is not None and self.table.hands[seat] is not None

    async def show(self, interaction=None, screen=None):
        await super().show(interaction, screen)
        if interaction is not None:
            self.shown_at = time.monotonic()

    async def act(self, interaction, action, value):
        if self.phase != PLAY:
            if action in ("put", "take", "keep", "cards"):
                raise GameError("This game is over.")
            return await self.gather(interaction, action)
        seat = self._seat(interaction.user)
        if action == "cards":
            return await self.show_cards(interaction, seat)
        if action == "leave":
            return await self._stand_up(interaction, seat)
        return await self._turn(interaction, seat, action, value)

    # ------------------------------------------------------------------- playing

    def _name(self, seat: int) -> str:
        return f"**{money.plain(self.people[seat].name)}**"

    def _play(self, card: clash.Card, colour: str):
        seat = self.turn
        hit = self.table.play(card, colour)
        words = f"{self._name(seat)}: {clash.name(self.table.top)}."
        if hit is not None:
            other, drew = hit
            words += f" {self._name(other)} " + (f"draws {drew} and misses a turn." if drew else "misses a turn.")
        elif card.face == clash.TURN:
            words += " The direction changes."
        if self.table.hands[seat] and len(self.table.hands[seat]) == 1:
            words += " **Last card!**"
        self.said.append(words)

    def _draw(self) -> clash.Card | None:
        seat = self.turn
        card = self.table.draw()
        self.said.append(f"{self._name(seat)} draws a card." if card else f"{self._name(seat)} cannot draw any more.")
        return card

    async def _turn(self, interaction, seat: int, action: str, value: str):
        table, before = self.table, set(self.table.playing())
        if action == "put":
            colour, _, face = value.partition("|")
            joker = face in (clash.JOKER, clash.THREE)
            card = clash.Card("" if joker else colour, face)
            if card not in table.possible(seat) or joker and colour not in clash.COLOURS:
                raise GameError("That card does not fit.")
            self._play(card, colour)
        elif action == "take" and not table.drawn:
            self._draw()
        elif action == "keep" and table.drawn:
            table.keep()
        else:
            raise GameError("That is not possible now.")
        person = self.people[seat]
        person.missed, self.note = 0, ""
        await self._after()
        # The press came from the private message, so that one is the answer.
        view, file = await self._render(await self.cards(seat))
        if time.monotonic() - self.shown_at > MOVE_ON:
            await self._move_on(interaction)
        else:
            await interaction.response.edit_message(view=view, attachments=[file] if file else [],
                                                    allowed_mentions=NOBODY)
            person.peek, person.peeked = interaction, time.monotonic()
            await self.update()
        await self.refresh_cards(before - {seat})

    async def _move_on(self, interaction):
        """Post the table again, because Discord only lets the old message change for a while."""
        await self.update(Screen(self.game, "This table goes on in a newer message below."))
        view, file = await self._render()
        await interaction.response.send_message(view=view, file=file, allowed_mentions=NOBODY)
        self.origin, self.shown_at = interaction, time.monotonic()

    async def time_up(self):
        table, seat = self.table, self.turn
        person = self.people[seat]
        if person.member is None:
            if choice := table.think():
                self._play(*choice)
            elif table.drawn:
                table.keep()
            else:
                self._draw()
        else:
            person.missed += 1
            if person.missed >= self.missed_most:
                self.note = f"{money.plain(person.name)} did not react and had to stand up."
                await self._leave(seat)
            else:
                if not table.drawn:
                    self._draw()
                if table.drawn:
                    table.keep()
        await self._after()
        await self.update()
        await self.refresh_cards()

    async def _after(self):
        if self.phase != PLAY:
            return
        if self.table.over:
            await self._finish()
        else:
            self.moved()

    async def _stand_up(self, interaction, seat: int):
        self.note = f"{money.plain(self.people[seat].name)} left the table."
        await self._leave(seat)
        await self._after()
        await self.show(interaction)
        await self.refresh_cards()

    async def _leave(self, seat: int):
        person = self.people[seat]
        person.place = len(self.table.playing())
        self.table.leave(seat)
        person.gone = True
        await self._count(person, 0, "Left the table")
        if self.players:
            self.owner = self.players[0]
        else:
            await self._finish()        # Nobody wants to watch bots play each other.

    async def _finish(self):
        """Somebody has no cards left, or only one player is left."""
        self.phase, table = OVER, self.table
        left = sorted(table.playing(), key=lambda seat: (seat != table.winner, len(table.hands[seat])))
        for place, seat in enumerate(left, start=1):
            self.people[seat].place = place
        for seat in left:
            person, cards = self.people[seat], len(table.hands[seat])
            won = seat == table.winner
            await self._count(person, self.stake * len(self.people) if won else 0,
                              "Won" if won else f"{cards} card{'s' * (cards != 1)} left", won)
        self._changed.set()

    async def _count(self, person, payout: int, detail: str, won: bool = False):
        if person.member is None:
            return
        detail = f"{detail}, against {len(self.people) - 1}"
        if person.bet is not None:
            await self.bank.settle(person.bet, payout, detail, capped=False)
        else:
            await self.store.add(person.member.id, self.game, "won" if won else "lost", detail)
            await self.store.count(person.member.id, self.game, won=won, lost=not won)

    async def abandon(self):
        await self._pay_back("The bot restarted")

    # --------------------------------------------------------------- private cards

    async def cards(self, seat):
        table, hand = self.table, self.table.hands[seat]
        if self.phase != PLAY:
            return Screen(self.game, "🎉 You win!" if seat == table.winner else "The game is over.")
        mine, rows, below = table.turn == seat, [], "Only you can see this. It changes with every turn while you play"
        fitting = table.possible(seat) if mine else []
        if mine and fitting:
            options = [(f"{card.colour}|{card.face}", clash.name(card), "") for card in fitting if not card.joker]
            options += [(f"{colour}|{card.face}", f"{clash.name(card)}, then {name}", f"{clash.SIGNS[colour]} {name}")
                        for card in fitting if card.joker for colour, name in clash.COLOURS.items()]
            rows.append(Menu(f"put~{self.step}", "Play a card…", tuple(options)))
        if mine:
            rows.append([Button("keep", "Keep it and end my turn", GREY, "✋")] if table.drawn else
                        [Button("take", "Draw a card", BLUE if fitting else GREEN, "🎴")])
        words = "Waiting for " + self._name(table.turn) + "." if not mine else \
            "The card you drew fits. Play it or keep it." if table.drawn else \
            "It is your turn!" if fitting else "It is your turn, but nothing fits. Draw a card."
        picture = await asyncio.to_thread(scenes.clash_hand, hand, set(fitting), table.top, mine)
        return Screen(self.game, words, picture, rows, below, alt="Your cards: " + ", ".join(map(clash.name, hand)))

    # ----------------------------------------------------------------- the message

    async def _picture(self):
        table = self.table
        seats = [{"name": person.name, "cards": len(hand or ()), "gone": hand is None, "next": not table.over
                  and self.phase == PLAY and seat == table.turn, "won": seat == table.winner}
                 for seat, (person, hand) in enumerate(zip(self.people, table.hands, strict=True))]
        return await asyncio.to_thread(scenes.clash, seats, table.top, table.way, len(table.stock))

    def _alt(self) -> str:
        counts = ", ".join(f"{person.name} {len(hand)}" for person, hand in zip(
            self.people, self.table.hands, strict=True) if hand is not None)
        return f"On top: {clash.name(self.table.top)}. Cards: {counts}"

    async def playing(self):
        person = self.people[self.turn]
        lines = [*([self.note] if self.note else []), *self.said, ""]
        lines.append(f"{self._name(self.turn)} is thinking…" if person.member is None else
                     f"{person.member.mention}, it is your turn. Open **My cards**. ⏳ <t:{self.ends}:R>")
        return Screen(self.game, "\n".join(lines).strip(), await self._picture(), [
            [Button("cards", "My cards", BLUE, "🎴"), Button("leave", "Leave the table", RED, "🚪")]], alt=self._alt())

    async def result(self):
        currency = await self.service.currency()
        lines = [*([self.note] if self.note else []), *list(self.said)[-1:], ""]
        for person in sorted(self.people, key=lambda person: person.place):
            hand = self.table.hands[self.people.index(person)]
            sign = {1: "🥇", 2: "🥈", 3: "🥉"}.get(person.place, f"**#{person.place}**")
            line = f"{sign} {money.plain(person.name)}"
            if hand is None:
                line += " left"
            elif hand:
                line += f" · {len(hand)} card{'s' * (len(hand) != 1)} left"
            elif self.stake:
                line += f" gets {currency.text(self.stake * len(self.people))}"
            lines.append(line)
        return Screen(self.game, "\n".join(lines).strip(), await self._picture(),
                      [[Button("again", "New table", GREEN, "🔁")]], alt=self._alt())
