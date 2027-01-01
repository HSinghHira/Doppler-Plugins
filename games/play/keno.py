"""Keno in Discord."""

import asyncio
import re

from .. import pictures, scenes
from ..errors import GameError
from ..rules import keno
from ..screen import GREY, Button, Menu, Screen
from .table import BET, Table


class KenoTable(Table):
    game = "keno"

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.numbers, self.drawn, self.times = self._lucky(5), [], 0

    def _lucky(self, count: int) -> list[int]:
        return sorted(self.rng.sample(range(1, keno.NUMBERS + 1), count))

    def options(self):
        return [Menu("lucky", "How many numbers?", tuple(
            (str(count), f"{count} lucky number{'s' * (count > 1)}",
             f"All of them right {'is' if self.free else 'pays'} {pictures.times(max(pays.values()))}")
            for count, pays in keno.PAYS.items()),
            str(len(self.numbers)))]

    async def choose(self, action, value):
        if value.isdigit() and 1 <= int(value) <= keno.MOST:
            self.numbers = self._lucky(int(value))

    def _label(self) -> str:
        return "Multiplier" if self.free else "Pays"

    def _typed(self, text: str) -> list[int]:
        numbers = sorted({int(part) for part in re.findall(r"[0-9]{1,6}", text)})
        if not 1 <= len(numbers) <= keno.MOST or numbers[0] < 1 or numbers[-1] > keno.NUMBERS:
            raise GameError(f"Write 1 to {keno.MOST} numbers from 1 to {keno.NUMBERS}, such as 3 17 24.")
        return numbers

    async def act(self, interaction, action, value):
        if self.phase == BET and action == "numbers":
            async def typed(answer, text):
                self.numbers = self._typed(text)
                await self.show(answer)

            return await interaction.response.send_modal(self.ask(
                "Your numbers", f"1 to {keno.MOST} numbers from 1 to {keno.NUMBERS}", typed,
                value=" ".join(map(str, self.numbers)), hint="3 17 24", most=60))
        if self.phase == BET and action == "other":
            self.numbers = self._lucky(len(self.numbers))
            return await self.show(interaction)
        return await super().act(interaction, action, value)

    async def choosing(self):
        screen = await super().choosing()
        screen.rows.insert(1, [Button("numbers", "Choose my numbers", GREY, "✏️"),
                               Button("other", "Other lucky numbers", GREY, "🎲")])
        screen.alt = f"Your numbers: {', '.join(map(str, self.numbers))}"
        return screen

    def cover(self):
        return scenes.keno(self.numbers, [], str(len(self.numbers)), "", self._label())

    def play_label(self):
        return "Draw"

    async def begin(self, interaction):
        self.drawn = keno.draw(self.rng)
        self.times = keno.worth(self.numbers, self.drawn)
        await self.settle(self.times, f"{self._hits()} of {len(self.numbers)} numbers right")
        await self.reveal(interaction, lambda: scenes.keno_movie(self.numbers, self.drawn), "Ten numbers are drawn")

    def _hits(self) -> int:
        return len(set(self.numbers) & set(self.drawn))

    async def result(self):
        text = f"**{self._hits()} of {len(self.numbers)}** numbers are right" + (
            f", which {'makes' if self.free else 'pays'} {pictures.times(self.times)}." if self.times else ".")
        picture = await asyncio.to_thread(scenes.keno, self.numbers, self.drawn, self.amount(self.paid), self.tone(),
                                          self._label())
        return Screen(
            self.game, f"{text}\n{await self.verdict()}", picture, below=await self.have(),
            alt=f"Your numbers: {', '.join(map(str, self.numbers))}. Drawn: {', '.join(map(str, sorted(self.drawn)))}")
