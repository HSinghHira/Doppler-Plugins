"""Earning, spending and looking up coins. Events, commands and the dashboard all end up here.

The wallets are shared with other plugins, see wallets.py, so a balance
can change at any time without this plugin.
"""

import asyncio
import contextlib
import random
import time
from weakref import WeakValueDictionary

import discord

from .access import Config, has_role
from .errors import ShopError
from .guard import operation
from .income import Income
from .items import Items
from .journal import Journal, sentence
from .money import Currency, count
from .purse import Purse
from .shop import Shop
from .store import Store
from .wallets import OWN, EconomyError, InsufficientFunds, move_to_doppler

MAX_EXCLUDED = 100
VOICE_SECONDS = 600
DAILY_AFTER = 20 * 3600      # A little less than a day, so that the time does not move later and later.
STREAK_LOST_AFTER = 48 * 3600
HISTORY_DAYS = 90
TICK = 60
# What the page can filter the history by, and the kinds of entries behind it.
FILTERS = {
    "all": ("daily", "pay", "buy", "refund", "ended", "expired", "interrupted", "staff", "reset", "reset_items",
            "forget", "item_buy", "item_back", "trade", "use", "staff_item", "item_deleted", "done", "refused", "rob",
            "caught", "staff_role"),
    "shop": ("buy", "refund", "ended", "expired", "interrupted", "item_buy", "item_back"),
    "items": ("item_buy", "item_back", "trade", "use", "staff_item", "item_deleted", "done", "refused"),
    "pay": ("pay", "trade"),
    "daily": ("daily",),
    "rob": ("rob", "caught"),
    "staff": ("staff", "staff_role", "staff_item", "reset", "reset_items", "forget", "item_deleted", "done", "refused",
              "ended"),
}
SORTS = ("total", "wallet", "bank")
STATISTICS_DAYS = 30


class EconomyService:
    def __init__(self, plugin):
        self.bot, self.log, self.settings = plugin.bot, plugin.log, plugin.settings
        self.economy = plugin.wallets
        self.store = Store(plugin.ctx.db)
        self.purse, self.shop = Purse(self), Shop(self)
        self.income, self.items = Income(self), Items(self)
        self.journal = Journal(self)
        self.stopping = False
        self.running, self.idle = 0, asyncio.Event()  # For guard.py.
        self.idle.set()
        self.failures: list[str] = []  # What Discord refused the last time, for the page.
        self.excluded: dict[int, str] = {}
        self.views: set = set()        # Messages in Discord whose buttons still work.
        self._chatted: dict[int, float] = {}
        self._talked: dict[int, float] = {}
        self._ticked = time.monotonic()
        self._pruned = 0.0
        self._task: asyncio.Task | None = None
        self._started: set[int] = set()
        self._locks: WeakValueDictionary = WeakValueDictionary()

    async def start(self):
        await self.store.migrate()
        self.excluded = await self.store.excluded()
        self._started = await self.store.started()
        for part in (self.purse, self.shop, self.income, self.items):
            await part.start()
        if not OWN:
            await move_to_doppler(self.store, self.economy, self.log)
        self._task = asyncio.create_task(self._run(), name="economy")

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        for view in list(self.views):
            view.stop()
        try:
            await asyncio.wait_for(self.idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a purchase was still being handled.")
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def lock(self, user_id: int) -> asyncio.Lock:
        """Held while one member's reward or purchases change."""
        return self._locks.setdefault(user_id, asyncio.Lock())

    @contextlib.asynccontextmanager
    async def both_locks(self, one: int, other: int):
        """For what happens between two members. Always in the same order, so that nobody waits forever."""
        async with self.lock(min(one, other)), self.lock(max(one, other)):
            yield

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
        config = await self.config()
        await self._pay_newcomers(guild, config)
        if config.income_auto:
            await self.income.pay_all(guild, config)
        refused = await self.shop.look_after(guild)
        if problem := await self.journal.post(guild, config):
            refused.append(problem)
        for message in set(refused) - set(self.failures):
            self.log.warning("%s", message)
        self.failures = refused
        if now - self._pruned > 3600 or not self._pruned:
            self._pruned = now
            await self.store.prune(int(time.time()) - HISTORY_DAYS * 86_400)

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
                    amount = await self.income.boosted(member, config.voice_coins)
                    await self.purse.credit(member, amount, "voice", config)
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

    def channel(self, channel_id: int) -> discord.TextChannel | None:
        """A text channel the bot can post in, or None."""
        guild = self.guild
        channel = guild.get_channel(channel_id) if guild and channel_id else None
        return channel if isinstance(channel, discord.TextChannel) else None

    def channel_problem(self, guild, channel_id: int, what: str) -> str | None:
        channel = self.channel(channel_id)
        if channel is None:
            return f"The channel for {what} no longer exists or is not a text channel. Choose another in Settings."
        permissions = channel.permissions_for(guild.me)
        missing = [
            name for key, name in (("view_channel", "View Channel"), ("send_messages", "Send Messages"),
                                   ("embed_links", "Embed Links")) if not getattr(permissions, key)
        ]
        return f"The bot cannot post {what} in #{channel.name}: missing {', '.join(missing)}." if missing else None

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
            problems = [
                config.need_problem(guild), *self.shop.problems(guild, config), *self.items.problems(guild, config),
                *self.income.problems(guild, config), *self.failures,
            ]
        return {
            "connected": guild is not None,
            "currency": {**(await self.currency()).describe(), "own": OWN},
            "bank": config.bank or bool(await self.store.bank()),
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
            amount = await self.income.boosted(member, amount)
            await self.purse.credit(member, amount, "chat", config)

    async def _pay_newcomers(self, guild, config: Config):
        """Coins to start with, for whoever joined after staff turned this on."""
        since = await self.store.mark("start_since")
        if not config.start_coins:
            if since:
                await self.store.set_mark("start_since", 0)
            return
        if not since:
            since = int(time.time())
            await self.store.set_mark("start_since", since)
        for member in list(guild.members):
            if self.stopping:
                return
            if member.id in self._started or not member.joined_at or member.joined_at.timestamp() < since \
                    or not config.takes_part(member):
                continue
            self._started.add(member.id)
            await self.store.note_started(member.id)
            await self.purse.credit(member, config.start_coins, "start", config)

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
                amount = await self.purse.credit(member, amount, "daily", config)
                balance = await self.economy.balance(member)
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
        room = None if recipient.bot else await self.purse.room(recipient, config)
        if room is not None and room < amount:
            raise ShopError("They cannot carry that many coins.")
        try:
            await self.economy.transfer(sender, recipient, amount)
        except InsufficientFunds:
            have = (await self.currency()).text(await self.economy.balance(sender))
            raise ShopError(f"You only have {have}.") from None
        await self.store.record("pay", sender.id, amount, other_id=recipient.id)

    # -------------------------------------------------------------- who has what

    @operation
    async def balance(self, member) -> dict:
        """A member's coins, place and boosts. The place is None for whoever has nothing."""
        if member.bot:
            raise ShopError("Bots have no coins.")
        people = await self._present(member.guild)
        both = await self.purse.both(member)
        return {
            **both, "total": both["wallet"] + both["bank"],
            "rank": next((row["rank"] for row in people if row["member"].id == member.id), None),
            "percent": await self.income.boosted(member, 100),
            "boost": await self.store.effect(member.id, "boost"),
            "shield": (await self.store.effect(member.id, "shield"))[1],
        }

    async def _present(self, guild, sort: str = "total") -> list[dict]:
        """Everybody here who has some, richest first."""
        wallets = {row["user_id"]: row["balance"] for row in await self.economy.top(limit=None)}
        bank, rows = await self.store.bank(), []
        for user_id in {**wallets, **bank}:
            member = guild.get_member(user_id)
            if member is not None and not member.bot:
                row = {"member": member, "wallet": wallets.get(user_id, 0), "bank": bank.get(user_id, 0)}
                rows.append({**row, "total": row["wallet"] + row["bank"]})
        rows = sorted((row for row in rows if row[sort]), key=lambda row: (-row[sort], row["member"].id))
        return [{**row, "rank": rank} for rank, row in enumerate(rows, start=1)]

    @operation
    async def leaderboard(self, offset: int = 0, limit: int = 10, search: str = "", sort: str = "total") -> dict:
        guild = self.require_guild()
        people = await self._present(guild, sort)
        total = sum(row["total"] for row in people)
        if search:
            seen = {row["member"].id for row in people}
            # Also who has nothing yet, so that staff can give them some.
            people += [
                {"member": member, "wallet": 0, "bank": 0, "total": 0, "rank": None}
                for member in sorted(guild.members, key=lambda one: one.display_name.casefold())
                if not member.bot and member.id not in seen
            ]
            people = [row for row in people if self._fits(row["member"], search)]
        return {
            "total": len(people), "coins": total,
            "members": [
                {**self.describe(row["member"].id), **{key: row[key] for key in ("rank", "wallet", "bank", "total")}}
                for row in people[offset:offset + limit]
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
        currency, entries = await self.currency(), []
        for row in rows:
            user, other = (self.describe(row[key]) if row[key] else None for key in ("user_id", "other_id"))
            amount = 0 if row["kind"] == "interrupted" else row["amount"]
            if user_id and user_id == row["other_id"] and row["kind"] in ("trade", "rob"):
                amount = -amount  # What one gains, the other loses.
            elif user_id and user_id == row["user_id"] and row["kind"] == "pay":
                amount = -amount
            elif user_id and user_id != row["user_id"] and row["kind"] == "caught":
                amount = 0  # The fine of somebody else.
            entries.append({
                "at": row["at"], "kind": row["kind"], "amount": amount,
                "two_sided": row["kind"] == "pay" and not user_id,
                "text": sentence(row, user["name"] if user else "", other["name"] if other else "", currency),
            })
        return {"total": total, "entries": entries, "days": HISTORY_DAYS}

    # ------------------------------------------------------------------ staff

    @operation
    async def change(self, member, action: str, amount: int, by: int = 0, bank: bool = False) -> int:
        """Give, take or set somebody's coins. `by` is who did it, or 0 for the dashboard. Returns the new balance."""
        if member.bot:
            raise ShopError("Bots have no coins.")
        async with self.lock(member.id):
            before = await (self.store.banked(member.id) if bank else self.economy.balance(member))
            if action == "take" and before < amount:
                raise ShopError(f"They only have {(await self.currency()).text(before)}{' in the bank' * bank}.")
            change = {"give": amount, "take": -amount, "set": amount - before}[action]
            after = before + change
            if bank:
                await self.purse.change_bank(member.id, change)
            elif action == "give":
                after = await self.economy.add(member, amount)
            elif action == "set":
                after = await self.economy.set(member, amount)
            else:
                try:
                    after = await self.economy.take(member, amount)
                except InsufficientFunds:
                    raise ShopError("They have just spent some of it. Try again.") from None
            if change:
                await self.store.count_flow("staff", change)
                await self.store.record("staff", member.id, change, action, by)
        return after

    @operation
    async def change_role(self, role_id: int, action: str, amount: int, by: int = 0) -> dict:
        """Give coins to everybody with a role, or take them. Whoever has less loses what is there."""
        role = self.require_guild().get_role(role_id)
        if role is None:
            raise ShopError("That role does not exist.", 404)
        members, moved = [], 0
        for member in list(role.guild.members):
            if member.bot or not (role.is_default() or has_role(member, role_id)):
                continue
            async with self.lock(member.id):
                if action == "give":
                    await self.economy.add(member, amount)
                    await self.store.count_flow("staff", amount)
                    moved += amount
                else:
                    moved += await self.purse.fine(member, amount, "staff")
            members.append(member)
        if members:
            change = amount if action == "give" else -amount
            await self.store.record("staff_role", 0, change, role.name.removeprefix("@"), by)
        return {"members": len(members), "coins": moved}

    @operation
    async def reset_all(self, items: bool = False, by: int = 0):
        """Empty every wallet and bank account, also of members who left, or take everybody's items."""
        self.require_guild()
        if items:
            await self.store.empty_inventories()
            await self.store.record("reset_items", 0, 0, other_id=by)
            return
        had_bank = bool(await self.store.bank())
        for row in await self.economy.top(limit=None):
            await self._empty(row["user_id"])
        await self.store.empty_bank()
        await self.store.record("reset", 0, 0, "bank" if had_bank else "", by)

    async def _empty(self, user_id: int):
        try:
            await self.economy.set(user_id, 0)
        except EconomyError:
            pass  # A bot's wallet, which nobody can use anyway.

    async def _gone(self, guild) -> set[int]:
        wallets = {row["user_id"] for row in await self.economy.top(limit=None)}
        return {user_id for user_id in wallets | set(await self.store.bank()) if guild.get_member(user_id) is None}

    @operation
    async def forget_gone(self, by: int = 0) -> int:
        """Empty the wallets, accounts and inventories of everybody who left."""
        gone = await self._gone(self.require_guild())
        for user_id in gone:
            async with self.lock(user_id):
                await self._empty(user_id)
                await self.store.atomic(("DELETE FROM bank WHERE user_id = ?", user_id),
                                        ("DELETE FROM inventory WHERE user_id = ?", user_id))
        if gone:
            await self.store.record("forget", 0, 0, str(len(gone)), by)
        return len(gone)

    @operation
    async def statistics(self) -> dict:
        """How many coins there are, and where they came from and went."""
        guild = self.require_guild()
        people, flows = await self._present(guild), await self.store.flows(STATISTICS_DAYS)
        everything = sum(row["balance"] for row in await self.economy.top(limit=None)) \
            + sum((await self.store.bank()).values())
        present = sum(row["total"] for row in people)
        return {
            "days": STATISTICS_DAYS, "members": len(people), "wallets": sum(row["wallet"] for row in people),
            "bank": sum(row["bank"] for row in people), "gone_members": len(await self._gone(guild)),
            "gone_coins": everything - present,
            "middle": sorted(row["total"] for row in people)[len(people) // 2] if people else 0,
            "flows": [{"kind": kind, "plus": plus, "minus": minus}
                      for kind, (plus, minus) in sorted(flows.items(), key=lambda flow: -sum(flow[1]))],
        }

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
