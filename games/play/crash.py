"""Crash in Discord. The message changes about every two seconds while the rocket flies."""

import asyncio
import time

from .. import pictures
from ..rules import crash
from ..screen import GREEN, Button, Menu, Screen
from .table import PLAY, Table

TICK = 1.8


class CrashTable(Table):
    game = "crash"
    target = 0          # Where to get out automatically, or 0.
    point = 0
    began = 0.0
    reached = 100
    patient = True      # A press in the moment in which the picture changes still counts.
    pressed = 0.0

    async def press(self, interaction, action, value):
        self.pressed = time.monotonic()
        await super().press(interaction, action, value)

    def options(self):
        return [Menu("target", "Get out automatically?", (
            ("0", "I decide myself", "With the button, while the rocket flies"),
            *((str(target), f"At {pictures.times(target)}", f"Comes this far {self._chance(target)}% of the time")
              for target in crash.TARGETS)), str(self.target))]

    def _chance(self, target: int) -> int:
        return round((100 - self.service.edge) * 100 / target)

    async def choose(self, action, value):
        if value in ("0", *map(str, crash.TARGETS)):
            self.target = int(value)

    def play_label(self):
        return "Launch"

    async def begin(self, interaction):
        self.point, self.reached = crash.crash_point(self.rng, self.service.edge), 100
        await self.show(interaction)
        # Counted from when everybody can see the rocket.
        self.began = time.monotonic()
        self.start_task(self._fly())

    def _now(self) -> int:
        return crash.multiplier(time.monotonic() - self.began)

    async def _end(self) -> tuple[int, float]:
        """Where the flight ends if nobody presses anything: the target, the highest win or the explosion."""
        limit = await self.most()
        stops = [self.target or crash.HIGHEST, crash.HIGHEST]
        if limit:
            stops.append(max(101, -(-limit * 100 // self.bet.stake)))
        stop = min(stops)
        return (stop if crash.survives(stop, self.point) else 0), crash.moment(min(stop, self.point))

    async def _fly(self):
        stop, last = await self._end()
        while True:
            left = self.began + last - time.monotonic()
            await asyncio.sleep(max(0.0, min(TICK, left)))
            async with self.lock:
                if self.phase != PLAY:
                    return
                if time.monotonic() - self.began >= last:
                    await self._land(stop)
                    break
                self.reached = self._now()
                await self.update()
        await self.finish()

    async def _land(self, reached: int):
        """End the flight, at a multiplier or with 0 for an explosion."""
        self.reached = reached or self.point
        self.service.note_recent("crash", self.point)
        point = pictures.times(self.point)
        await self.settle(reached, f"Out at {pictures.times(reached)}, it went to {point}" if reached
                          else f"Exploded at {point}")

    async def move(self, interaction, action, value):
        if action != "out":
            return await self.show(interaction)
        now = crash.multiplier(self.pressed - self.began)
        await self._land(now if crash.survives(now, self.point) else 0)
        return await self.finish(interaction)

    async def leave(self):
        await self._land(0)

    async def playing(self):
        currency = await self.service.currency()
        now = self.bet.stake * self.reached // 100
        below = f"Gets out automatically at {pictures.times(self.target)}" if self.target else \
            "You get what the rocket has reached when you press, or a little more than the picture shows"
        words = "Get out in time!" if self.free else f"Worth {currency.plain(now)}"
        picture = await asyncio.to_thread(pictures.crash, self.reached, "flying", words)
        return Screen(self.game, self.head(currency), picture,
                      [[Button("out", "Get out!", GREEN, "🪂")]], below,
                      alt=f"The rocket is at {pictures.times(self.reached)}")

    async def result(self):
        saved = self.paid > 0
        words = "The rocket exploded"
        if saved:
            words = "You got out in time" if self.free else f"You got out with {self.paid:,}"
        picture = await asyncio.to_thread(pictures.crash, self.reached, "saved" if saved else "crashed", words,
                                          self.service.recent("crash"))
        text = await self.verdict()
        text = f"🪂 Out at **{pictures.times(self.reached)}**. {text}\n-# The rocket would have exploded at " \
               f"{pictures.times(self.point)}." if saved else f"💥 Exploded at **{pictures.times(self.point)}**. {text}"
        return Screen(self.game, text, picture, below=await self.have(), alt=self.detail)
