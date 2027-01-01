"""Earning, spending and looking up coins. Events, commands and the dashboard all end up here.

The wallets themselves belong to Doppler and are shared with other plugins, so
a balance can change at any time without this plugin.
"""

import asyncio
import functools
import random
import time
from weakref import WeakValueDictionary

import discord

from dopplerbot.plugins.api import EconomyError, InsufficientFunds

from .access import Config, has_role
from .errors import ShopError
from .money import Currency, count
from .shop import Shop
from .store import Store

MAX_EXCLUDED = 100
VOICE_SECONDS = 600
DAILY_AFTER = 20 * 3600      # A little less than a day, so that the time does not move later and later.
STREAK_LOST_AFTER = 48 * 3600
HISTORY_DAYS = 90
TICK = 60
# What the page can filter the history by, and the kinds of entries behind it.
FILTERS = {
    "all": ("daily", "pay", "buy", "refund", "ended", "expired", "interrupted", "staff", "reset"),
    "shop": ("buy", "refund", "ended", "expired", "interrupted"),
    "pay": ("pay",),
    "daily": ("daily",),
    "staff": ("staff", "reset"),
}


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise ShopError("Economy is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


class EconomyService:
    def __init__(self, plugin):
        self.bot, self.log, self.settings = plugin.bot, plugin.log, plugin.settings
        self.economy = plugin.ctx.economy
        self.store = Store(plugin.ctx.db)
        self.shop = Shop(self)
        self.stopping = False
        self.failures: list[str] = []  # What Discord refused the last time, for the page.
        self.excluded: dict[int, str] = {}
        self.views: set = set()        # Messages in Discord whose buttons still work.
        self._chatted: dict[int, float] = {}
        self._talked: dict[int, float] = {}
        self._ticked = time.monotonic()
        self._pruned = 0.0
        self._task: asyncio.Task | None = None
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._locks: WeakValueDictionary = WeakValueDictionary()

    async def start(self):
        await self.store.migrate()
        self.excluded = await self.store.excluded()
        await self.shop.start()
        self._task = asyncio.create_task(self._run(), name="economy")

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        for view in list(self.views):
            view.stop()
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a purchase was still being handled.")
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def lock(self, user_id: int) -> asyncio.Lock:
        """Held while one member's reward or purchases change."""
        return self._locks.setdefault(user_id, asyncio.Lock())

    # ------------------------------------------------------------- every minute

    async def _run(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                await self.tick()
            except ShopError:
                return  # The plugin is stopping.
            except Exception:
                self.log.exception("Looking after coins and roles failed. It is tried again in a minute.")
            await asyncio.sleep(TICK)

    @operation
    async def tick(self):
        now, guild = time.monotonic(), self.guild
        passed, self._ticked = now - self._ticked, now
        if guild is None:
            return
        # Whoever is there now need not have been there through a long pause.
        await self._pay_talkers(guild, min(passed, 2 * TICK))
        refused = await self.shop.look_after(guild)
        for message in set(refused) - set(self.failures):
            self.log.warning("%s", message)
        self.failures = refused
        if now - self._pruned > 3600 or not self._pruned:
            self._pruned = now
            await self.store.prune_history(int(time.time()) - HISTORY_DAYS * 86_400)

    async def _pay_talkers(self, guild, seconds: float):
        config = await self.config()
        if not config.voice_coins:
            self._talked.clear()
            return
        for channel in guild.voice_channels:
            if channel == guild.afk_channel or self._place_excluded(channel):
                continue
            # Deafened people are away or waiting for coins.
            people = [
                member for member in channel.members
                if not member.bot and member.voice and not member.voice.self_deaf and not member.voice.deaf
            ]
            if len(people) < 2:
                continue
            for member in people:
                if self._role_excluded(member) or not config.takes_part(member):
                    continue
                talked = self._talked.get(member.id, 0) + seconds
                if talked >= VOICE_SECONDS:
                    talked -= VOICE_SECONDS
                    await self.economy.add(member, config.voice_coins)
                self._talked[member.id] = talked

    # ------------------------------------------------------------------ setup

    async def config(self) -> Config:
        return Config.read(await self.settings.all())

    async def currency(self) -> Currency:
        return Currency(**await self.economy.currency())

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while its members are not known yet."""
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        return guild if guild is not None and guild.chunked else None

    def require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise ShopError("The bot is still connecting to Discord. Try again in a moment.", 503)
        return self.guild

    def member(self, member_id: int):
        member = self.require_guild().get_member(member_id)
        if member is None:
            raise ShopError("That member is no longer here.", 404)
        return member

    @staticmethod
    def check_takes_part(member, config: Config):
        if config.takes_part(member):
            return
        if member.pending:
            raise ShopError("Accept the server's rules first.")
        role = member.guild.get_role(config.need_role_id)
        if role is None or role.is_default():
            raise ShopError("Coins are not set up yet. Staff still have to choose who takes part.")
        raise ShopError(f"Only members with {role.mention} take part.")

    @operation
    async def overview(self) -> dict:
        config, guild = await self.config(), self.guild
        problems = []
        if guild:
            problems = [config.need_problem(guild), *self.shop.problems(guild, config), *self.failures]
        return {
            "connected": guild is not None,
            "currency": (await self.currency()).describe(),
            "problems": list(dict.fromkeys(problem for problem in problems if problem)),
        }

    # ---------------------------------------------------------------- earning

    def _place_excluded(self, channel) -> bool:
        """Whether a channel, the channel of a thread, or their category earns nothing."""
        parent = getattr(channel, "parent", None) or channel
        places = (channel.id, parent.id, getattr(parent, "category_id", None))
        return any(self.excluded.get(place) == "channel" for place in places)

    def _role_excluded(self, member) -> bool:
        return any(self.excluded.get(role.id) == "role" for role in member.roles)

    @operation
    async def chatted(self, message):
        member, now = message.author, time.monotonic()
        if self._place_excluded(message.channel) or self._role_excluded(member):
            return
        config = await self.config()
        last = self._chatted.get(member.id)
        if (last is not None and now - last < config.chat_wait) or not config.takes_part(member):
            return
        self._chatted[member.id] = now
        if amount := random.randint(config.chat_min, config.chat_max):  # noqa: S311
            await self.economy.add(member, amount)

    @operation
    async def claim_daily(self, member) -> dict:
        config = await self.config()
        self.check_takes_part(member, config)
        if not config.daily_coins:
            raise ShopError("There is no daily reward on this server.")
        async with self.lock(member.id):
            now = int(time.time())
            claimed_at, streak = before = await self.store.daily(member.id)
            if 0 <= now - claimed_at < DAILY_AFTER:
                raise ShopError(f"You already had your daily reward. Come back <t:{claimed_at + DAILY_AFTER}:R>.")
            streak = streak + 1 if 0 <= now - claimed_at < STREAK_LOST_AFTER else 1
            amount = config.daily_coins + config.streak_bonus * (min(streak, config.streak_days) - 1)
            # Noted first, so that nobody gets it twice when something goes wrong in between.
            await self.store.set_daily(member.id, now, streak)
            try:
                balance = await self.economy.add(member, amount)
            except Exception:
                await self.store.set_daily(member.id, *before)
                raise
            await self.store.record("daily", member.id, amount, count(streak, "day") + " in a row")
        return {
            "amount": amount, "streak": streak, "balance": balance, "next": now + DAILY_AFTER,
            "lost": now + STREAK_LOST_AFTER,
        }

    # --------------------------------------------------------------- spending

    @operation
    async def pay(self, sender, recipient, amount: int):
        config = await self.config()
        if not config.allow_pay:
            raise ShopError("Members cannot pay each other on this server.")
        self.check_takes_part(sender, config)
        if recipient.bot:
            raise ShopError("Bots have no coins.")
        if recipient.id == sender.id:
            raise ShopError("You cannot pay yourself.")
        try:
            await self.economy.transfer(sender, recipient, amount)
        except InsufficientFunds:
            have = (await self.currency()).text(await self.economy.balance(sender))
            raise ShopError(f"You only have {have}.") from None
        await self.store.record("pay", sender.id, amount, other_id=recipient.id)

    @operation
    async def offers(self, member) -> list[dict]:
        return await self.shop.offers(member)

    @operation
    async def buy(self, member, role_id: int, price: int, days: int) -> dict:
        return await self.shop.buy(member, role_id, price, days)

    # -------------------------------------------------------------- who has what

    @operation
    async def balance(self, member) -> dict:
        """A member's coins and place. The place is None for whoever has nothing."""
        if member.bot:
            raise ShopError("Bots have no coins.")
        people = await self._present(member.guild)
        rank = next((rank for rank, other, _ in people if other.id == member.id), None)
        return {"balance": await self.economy.balance(member), "rank": rank}

    async def _present(self, guild) -> list[tuple[int, object, int]]:
        """Rank, member and coins of everybody here who has some, richest first."""
        rows = [(guild.get_member(row["user_id"]), row["balance"]) for row in await self.economy.top(limit=None)]
        here = [(member, balance) for member, balance in rows if member is not None and not member.bot]
        return [(rank, member, balance) for rank, (member, balance) in enumerate(here, start=1)]

    @operation
    async def leaderboard(self, offset: int = 0, limit: int = 10, search: str = "") -> dict:
        guild = self.require_guild()
        people = await self._present(guild)
        total = sum(balance for _, _, balance in people)
        if search:
            seen = {member.id for _, member, _ in people}
            # Also who has nothing yet, so that staff can give them some.
            people += [
                (None, member, 0) for member in sorted(guild.members, key=lambda one: one.display_name.casefold())
                if not member.bot and member.id not in seen
            ]
            people = [entry for entry in people if self._fits(entry[1], search)]
        return {
            "total": len(people), "coins": total,
            "members": [
                {**self.describe(member.id), "rank": rank, "balance": balance}
                for rank, member, balance in people[offset:offset + limit]
            ],
        }

    @staticmethod
    def _fits(member, search: str) -> bool:
        wanted = search.casefold()
        return wanted in member.display_name.casefold() or wanted in member.name.casefold()

    def describe(self, user_id: int) -> dict:
        member = self.guild.get_member(user_id) if self.guild else None
        return {
            "id": str(user_id), "present": member is not None,
            "name": member.display_name if member else f"Member {user_id}",
            "username": member.name if member else "",
        }

    @operation
    async def purchases(self, offset: int, limit: int, search: str = "") -> dict:
        guild, rows = self.require_guild(), await self.store.purchases()
        if search:
            rows = [
                row for row in rows
                if (member := guild.get_member(row["user_id"])) is not None and self._fits(member, search)
            ]
        found = []
        for row in rows[offset:offset + limit]:
            role, member = guild.get_role(row["role_id"]), guild.get_member(row["user_id"])
            found.append({
                "id": str(row["id"]), "member": self.describe(row["user_id"]), "price": row["price"],
                "role": role.name if role else f"Role {row['role_id']}", "bought_at": row["bought_at"],
                "expires_at": row["expires_at"], "missing": bool(member and not has_role(member, row["role_id"])),
            })
        return {"total": len(rows), "purchases": found}

    @operation
    async def history(self, show: str, user_id: int, offset: int, limit: int) -> dict:
        total, rows = await self.store.history(FILTERS[show], user_id, offset, limit)
        entries = []
        for row in rows:
            entry = {key: row[key] for key in ("at", "kind", "amount", "note")}
            for key in ("user", "other"):
                entry[key] = self.describe(row[f"{key}_id"]) if row[f"{key}_id"] else None
            entries.append(entry)
        return {"total": total, "entries": entries, "days": HISTORY_DAYS}

    # ------------------------------------------------------------------ staff

    @operation
    async def change(self, member, action: str, amount: int, by: int = 0) -> int:
        """Give, take or set somebody's coins. `by` is who did it, or 0 for the dashboard."""
        if member.bot:
            raise ShopError("Bots have no coins.")
        before = await self.economy.balance(member)
        if action == "give":
            after, change = await self.economy.add(member, amount), amount
        elif action == "take":
            try:
                after, change = await self.economy.take(member, amount), -amount
            except InsufficientFunds:
                raise ShopError(f"They only have {(await self.currency()).text(before)}.") from None
        else:
            after = await self.economy.set(member, amount)
            change = after - before
        if change:
            await self.store.record("staff", member.id, change, action, by)
        return after

    @operation
    async def reset_all(self, by: int = 0):
        """Empty every wallet, also those of members who left."""
        self.require_guild()
        for row in await self.economy.top(limit=None):
            try:
                await self.economy.set(row["user_id"], 0)
            except EconomyError:
                continue  # A bot's wallet, which nobody can use anyway.
        await self.store.record("reset", 0, 0, other_id=by)

    @operation
    async def put_item(self, role, price: int, description: str = "", days: int = 0, places: int = 0):
        self.require_guild()
        await self.shop.put(role, price, description, days, places)

    @operation
    async def remove_item(self, role_id: int):
        await self.shop.remove(role_id)

    @operation
    async def end_purchase(self, purchase_id: int, refund: bool):
        await self.shop.end(purchase_id, refund)

    @operation
    async def exclude(self, kind: str, item_id: int):
        guild = self.require_guild()
        item = guild.get_role(item_id) if kind == "role" else guild.get_channel(item_id)
        if item is None or (kind == "role" and item.is_default()):
            raise ShopError(f"That {kind} does not exist or cannot be used here.", 404)
        if item_id not in self.excluded and len(self.excluded) >= MAX_EXCLUDED:
            raise ShopError(f"There can be up to {MAX_EXCLUDED} channels and roles without coins.")
        await self.store.exclude(item_id, kind)
        self.excluded = await self.store.excluded()

    @operation
    async def include(self, item_id: int):
        if item_id not in self.excluded:
            raise ShopError("That is no longer on the list.", 404)
        await self.store.include(item_id)
        self.excluded = await self.store.excluded()
