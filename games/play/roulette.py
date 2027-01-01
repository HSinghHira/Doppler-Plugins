"""Roulette in Discord: place chips, then spin."""

import asyncio
import re

from .. import money, pictures
from ..errors import GameError
from ..fun import BASE
from ..rules import roulette
from ..screen import Button, Menu, Screen
from .table import Table

_TYPED = {spot.name.casefold(): key for key, spot in roulette.SPOTS.items()} | {
    "1-18": "low", "19-36": "high", "1-12": "dozen1", "13-24": "dozen2", "25-36": "dozen3",
}


class RouletteTable(Table):
    game = "roulette"
    number = 0

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.chips: list[tuple[str, int]] = []
        self.played: list[tuple[str, int]] = []

    @property
    def cost(self):
        return sum(stake for _, stake in self.chips)

    def ready(self):
        return bool(self.chips)

    def play_label(self):
        return "Spin"

    def options(self):
        # With a number of its own each time, Discord lets members choose the same field again.
        about = {1: "2 chips back", 2: "3 chips back"} if self.free else {1: "Pays 1:1", 2: "Pays 2:1"}
        return [Menu(f"place~{len(self.chips)}", "Place a chip…", (
            ("number", "Numbers…", ("36 chips back" if self.free else "Pays 35:1") + ". Type one or more."),
            *((key, roulette.SPOTS[key].name, about[roulette.SPOTS[key].pays]) for key in roulette.OUTSIDE),
        ))]

    async def summary(self, currency):
        if self.free:
            return "\n".join(f"- {roulette.SPOTS[spot].name}: {money.chips(stake // BASE)}"
                             for spot, stake in self._together(self.chips)) or "Place your first chip with the menu."
        lines = [f"Each chip: {currency.text(self.stake)}"]
        if self.chips:
            lines += [f"- {roulette.SPOTS[spot].name}: {stake:,}" for spot, stake in self._together(self.chips)]
            lines.append(f"Together: {currency.text(self.cost)}")
        else:
            lines.append("Place your first chip with the menu.")
        return "\n".join(lines)

    @staticmethod
    def _together(chips):
        found = {}
        for spot, stake in chips:
            found[spot] = found.get(spot, 0) + stake
        return list(found.items())

    async def restart(self):
        self.chips.clear()

    def place(self, spot: str):
        if len(self.chips) >= roulette.MAX_CHIPS:
            raise GameError(f"You can place up to {roulette.MAX_CHIPS} chips.")
        self.chips.append((spot, self.stake))

    def typed(self, text: str):
        """Numbers and fields, such as "7, 17, red"."""
        spots = []
        for part in re.split(r"[,;\n]+|\s+(?=\d+\b)", text.casefold()):
            part = part.strip()
            if not part:
                continue
            spot = f"n{int(part)}" if part.isascii() and part.isdigit() and len(part) < 3 else _TYPED.get(part, part)
            if spot not in roulette.SPOTS:
                raise GameError(f"There is no field “{money.plain(part[:30])}”. Use numbers from 0 to 36, red, black, "
                                "even, odd, 1-18, 19-36, 1-12, 13-24 or 25-36.")
            spots.append(spot)
        if len(self.chips) + len(spots) > roulette.MAX_CHIPS:
            raise GameError(f"You can place up to {roulette.MAX_CHIPS} chips.")
        for spot in spots:
            self.place(spot)

    async def choosing(self):
        screen = await super().choosing()
        chips = [(spot, str(stake // BASE) if self.free else money.short(stake))
                 for spot, stake in self._together(self.chips)]
        screen.picture = await asyncio.to_thread(pictures.betting, chips)
        screen.alt = "The roulette table with your chips"
        screen.rows.append([Button("undo", "Take the last chip back", emoji="↩️", off=not self.chips),
                            Button("clear", "Clear", off=not self.chips)])
        return screen

    def again(self, currency):
        rows = super().again(currency)      # There are always options.
        rows[0][1] = Button("table", "Change chips", emoji="✏️")
        return rows

    async def act(self, interaction, action, value):
        if self.phase == "bet":
            if action == "place" and value == "number":
                async def typed(answer, text):
                    self.typed(text)
                    await self.show(answer)

                return await interaction.response.send_modal(self.ask(
                    "Chips on numbers", "Numbers from 0 to 36", typed, hint="7, 17, 32"))
            if action == "place":
                if value not in roulette.OUTSIDE:
                    raise GameError("There is no such field.")
                self.place(value)
            elif action == "undo" and self.chips:
                self.chips.pop()
            elif action == "clear":
                self.chips.clear()
        return await super().act(interaction, action, value)

    async def begin(self, interaction):
        self.number, self.played = roulette.spin(self.rng), list(self.chips)
        self.service.note_recent("roulette", self.number)
        await self.pay(roulette.payout(self.played, self.number),
                       f"{self.number} {roulette.color(self.number)}, {'chips' if self.free else 'bet'} on "
                       + ", ".join(roulette.SPOTS[spot].name for spot, _ in self._together(self.played)))
        await self.reveal(interaction, lambda: pictures.wheel_movie(self.number), "The ball is rolling")

    async def result(self):
        change, color = self.paid - self.bet.stake, roulette.color(self.number)
        words = f"+{change:,}" if change > 0 else "Even" if not change else f"−{-change:,}"
        if self.free:
            words = self.amount(self.paid) if self.paid else "No win"
        hits = [f"- {roulette.SPOTS[spot].name}: " + (
                    f"{money.chips(back // BASE)} back" if self.free else f"{back:,}")
                for spot, stake in self._together(self.played) if self.number in roulette.SPOTS[spot].numbers
                for back in (stake * (roulette.SPOTS[spot].pays + 1),)]
        circle = {"red": "🔴", "black": "⚫", "green": "🟢"}[color]
        text = "\n".join([f"{circle} The ball landed on **{self.number}**.", await self.verdict(), *hits])
        picture = await asyncio.to_thread(pictures.wheel, self.number, self.service.recent("roulette"), words,
                                          self.tone())
        return Screen(self.game, text, picture, below=await self.have(),
                      alt=f"The wheel stopped at {self.number} {color}")
