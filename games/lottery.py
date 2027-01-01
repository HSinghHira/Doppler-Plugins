"""The lottery of the server: one draw at a time, which starts with its first ticket and outlives a restart.

A draw goes from open to drawn, when the winners are certain and written down, and to done once all are paid.
"""

import asyncio
import time

import discord

from . import scenes
from .bank import Bet
from .errors import GameError
from .money import plain
from .rules import lottery
from .screen import Screen

AGAIN = 60      # Seconds until a draw that failed is tried again.


class Lottery:
    def __init__(self, service):
        self.service, self.store, self.bank, self.log = service, service.store, service.bank, service.log
        self._lock = asyncio.Lock()     # Nobody buys tickets while the winners are drawn.
        self._next = 0.0
        self.failure: str | None = None     # Why the last winners were not announced.

    # ----------------------------------------------------------------- tickets

    async def buy(self, member, count: int) -> int:
        """Returns how many tickets the member has now."""
        config = await self.service.config()
        if "lottery" in config.off:
            raise GameError("Lottery is turned off on this server.")
        if member.pending:
            raise GameError("Accept the server's rules first.")
        async with self._lock:
            draw = await self.store.draw()
            if draw and (draw["state"] != "open" or draw["due"] <= time.time()):
                if not draw["free"] and not self.service.has_coins:
                    raise GameError("The last draw waits until the server's coins are back. Staff can turn on the "
                                    "Economy plugin for that.")
                raise GameError("The winners are being drawn right now. Try again in a moment.")
            if draw is None:
                draw_id = await self.store.open_draw(int(time.time()) + config.draw_hours * 3600, not config.gambling)
                try:
                    return await self._give(member, draw_id, count, config)
                except BaseException:
                    if not await self.store.tickets(draw_id):
                        await self.store.drop_draw(draw_id)
                    raise
            if bool(draw["free"]) is config.gambling:
                raise GameError(f"The tickets for this draw were {'free' if draw['free'] else 'paid for'}, so it ends "
                                f"the way it began. You can get one for the draw after <t:{draw['due']}:f>.")
            return await self._give(member, draw["id"], count, config)

    async def _give(self, member, draw_id: int, count: int, config) -> int:
        """For coins, or a single free one."""
        if config.gambling:
            return await self.bank.buy(member, draw_id, count, config)
        async with self.service.lock(member.id):
            if any(row["user_id"] == member.id for row in await self.store.tickets(draw_id)):
                raise GameError("You have your free ticket already. Good luck!")
            await self.store.bought(await self.store.begin(member.id, "lottery", 0), draw_id, 1)
            return 1

    async def share(self, member) -> tuple[int, int]:
        """A member's tickets, and everybody's."""
        draw = await self.store.draw()
        rows = await self.store.tickets(draw["id"]) if draw else []
        return sum(row["tickets"] for row in rows if row["user_id"] == member.id), sum(row["tickets"] for row in rows)

    async def describe(self) -> dict:
        draw, last, config = await self.store.draw(), await self.store.last_draw(), await self.service.config()
        rows = await self.store.tickets(draw["id"]) if draw and draw["state"] == "open" else []
        return {
            "free": bool(draw["free"]) if draw else not config.gambling,
            "due": draw["due"] if draw else 0, "tickets": sum(row["tickets"] for row in rows), "members": len(rows),
            "pot": lottery.pot(sum(row["stake"] for row in rows)) + config.pot_extra,
            "last": [{"name": self.service.describe(user)["name"], "prize": prize}
                     for user, prize in (last["winners"] if last else [])],
        }

    # ---------------------------------------------------------------- the draw

    async def tick(self):
        """Every few seconds. Also draws when the lottery was turned off, because the tickets are paid for."""
        if time.monotonic() < self._next:
            return
        draw = await self.store.draw()
        if draw is None or draw["state"] == "open" and draw["due"] > time.time():
            return
        if not draw["free"] and not self.service.has_coins:
            return      # Until they are back.
        self._next = time.monotonic() + AGAIN
        async with self._lock:
            if draw["state"] == "open":
                await self._decide(draw)
            draw = await self.store.draw()
            await self._pay(draw)
            await self.store.close_draw(draw["id"])
        self._next = 0.0
        await self._announce(draw)
        for session in list(self.service.sessions.values()):
            if session.game == "lottery" and not session.closed:
                await session.update()

    async def _decide(self, draw: dict):
        rows, config = await self.store.tickets(draw["id"]), await self.service.config()
        spent, winners = sum(row["stake"] for row in rows), []
        worth = {row["id"]: row["stake"] for row in rows}
        pot = 0
        if len(rows) > 1:
            pot = 0 if draw["free"] else lottery.pot(spent) + config.pot_extra
            chosen = lottery.draw({row["user_id"]: row["tickets"] for row in rows}, self.service.rng)
            if draw["free"]:
                chosen = chosen[:len(rows) - 1]     # A draw that everybody wins would be none.
            winners = [list(pair) for pair in zip(chosen, lottery.prizes(pot, len(chosen)), strict=True)]
            prizes = dict(winners)
            worth = {row["id"]: prizes.get(row["user_id"], 0) for row in rows}
        # Nobody has heard of it or been paid yet, so if the bot stops before this is complete, it draws again.
        await self.store.worth(worth)
        await self.store.drawn(draw["id"], pot, sum(row["tickets"] for row in rows), len(rows), winners)

    async def _pay(self, draw: dict):
        places = {user: place for place, (user, _) in enumerate(draw["winners"], start=1)}
        for row in await self.store.tickets(draw["id"]):
            if row["moving"]:
                continue        # Staff have to decide, after the next start.
            bet, count = Bet(row["id"], row["user_id"], "lottery", row["stake"]), f"{row['tickets']:,} tickets"
            async with self.service.lock(bet.user_id):
                if not draw["winners"]:
                    await self.bank.refund(bet, f"Nobody else took part. {count}")
                    continue
                place = places.get(bet.user_id)
                if draw["free"]:
                    words = f"{f'Place {place}' if place else 'No win'} of {draw['members']:,} members"
                    await self.store.finish(bet.id, 0, "won" if place else "lost", words)
                    await self.store.count(bet.user_id, "lottery", won=bool(place), lost=not place)
                    continue
                detail = f"Prize {place} of a pot of {draw['pot']:,}" if place else "No prize"
                await self.bank.settle(bet, row["worth"], f"{detail}, with {count} of {draw['tickets']:,}",
                                       capped=False)

    async def _announce(self, draw: dict):
        """Tell everybody, if there is a channel for it."""
        config = await self.service.config()
        if not config.lottery_channel_id or not draw["winners"]:
            return
        channel = self.service.lobby.channel(config.lottery_channel_id)
        if channel is None:
            self.failure = "The channel for lottery results no longer exists or is not a text channel."
            return
        currency, guild = await self.service.currency(), self.service.guild
        found = [(guild.get_member(user), self.service.describe(user)["name"], prize)
                 for user, prize in draw["winners"]]
        lines = [f"{sign} {member.mention if member else plain(name)} wins"
                 + ("" if draw["free"] else f" {currency.text(prize)}")
                 for sign, (member, name, prize) in zip("🥇🥈🥉", found, strict=False)]
        picture = await asyncio.to_thread(scenes.lottery_winners, [
            (name, "" if draw["free"] else f"{prize:,}") for _, name, prize in found])
        view, file = Screen(
            "lottery", "\n".join(lines), picture,
            below=f"{draw['tickets']:,} tickets from {draw['members']:,} members. Get yours for the next draw with "
                  "/game lottery", alt="The winners of the lottery").view("lobby", self.service.logos.ready)
        try:
            await channel.send(view=view, file=file, allowed_mentions=discord.AllowedMentions(
                users=[member for member, _, _ in found if member]))
            self.failure = None
        except (discord.HTTPException, OSError) as error:
            self.failure = f"The last lottery winners could not be announced in #{channel.name} " \
                           f"({type(error).__name__})."
            self.log.warning("%s", self.failure)
