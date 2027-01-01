"""Selling roles: buying, giving them back after a rejoin, and ending purchases."""

import asyncio
import time

import aiohttp
import discord

from dopplerbot.plugins.api import InsufficientFunds

from .access import has_role, out_of_reach
from .errors import ShopError
from .guard import operation

MAX_ITEMS = 25  # As many as fit into a menu in Discord.
MAX_DESCRIPTION = 80
MAX_DAYS = 365
MAX_PLACES = 100_000
DAY = 86_400
UNREACHABLE = (aiohttp.ClientError, OSError, TimeoutError)


class Shop:
    """Uses the service for wallets, settings and its locks. One purchase takes these steps:

    reserve a place, take the coins, note that it is paid, give the role, note that it is given.
    Whatever a crash leaves behind shows which of them are missing.
    """

    def __init__(self, service):
        self.service, self.bot, self.log = service, service.bot, service.log
        self.store, self.economy = service.store, service.economy
        self.items: dict[int, dict] = {}
        self._reserving = asyncio.Lock()

    async def start(self):
        self.items = await self.store.items()
        for row in await self.store.unpaid():
            # The bot stopped within the moment between taking the coins and
            # noting it. Nobody can tell which came first, so staff decide.
            self.log.warning("A purchase by %s for %s was interrupted.", row["user_id"], row["price"])
            await self.store.record("interrupted", row["user_id"], row["price"], self._name(row["role_id"]))
            await self.store.end(row["id"])

    def _name(self, role_id: int) -> str:
        guild = self.service.guild
        role = guild.get_role(role_id) if guild else None
        return role.name if role else f"Role {role_id}"

    # ------------------------------------------------------------- what is sold

    def problems(self, guild, config) -> list[str]:
        if not self.items:
            return []
        found = [out_of_reach(guild, role) for role in map(guild.get_role, self.items) if role is not None]
        found += [config.unfit(role) for role in map(guild.get_role, self.items)]
        if config.shop_waits(self.bot):
            found.insert(0, "Verifier is installed, so the shop is closed before you decide how to combine the two. In "
                            "the settings, set \"Who takes part\" to members with a role and choose Verifier's "
                            "verified role.")
        return [problem for problem in found if problem]

    @operation
    async def put(self, role, price: int, description: str = "", days: int = 0, places: int = 0):
        """Add a role to the shop, or change it. Roles that were bought before stay as they are."""
        self.service.require_guild()
        config = await self.service.config()
        if role is None:
            raise ShopError("That role does not exist.", 404)
        if problem := config.unfit(role):
            raise ShopError(problem)
        if role.id not in self.items and len(self.items) >= MAX_ITEMS:
            raise ShopError(f"The shop can have up to {MAX_ITEMS} roles.")
        description = " ".join(description.split())
        if len(description) > MAX_DESCRIPTION:
            raise ShopError(f"The description can have at most {MAX_DESCRIPTION} characters.")
        try:
            description.encode()
        except UnicodeEncodeError:
            raise ShopError("The description contains characters that cannot be saved.") from None
        await self.store.save_item(
            {"role_id": role.id, "price": price, "description": description, "days": days, "places": places}
        )
        self.items = await self.store.items()

    @operation
    async def remove(self, role_id: int):
        if role_id not in self.items:
            raise ShopError("That role is not in the shop.", 404)
        await self.store.remove_item(role_id)
        self.items = await self.store.items()

    @operation
    async def offers(self, member) -> list[dict]:
        """What this member sees in the shop."""
        config, guild, offers = await self.service.config(), member.guild, []
        self.check_open(member, config)
        for role_id, item in self.items.items():
            role = guild.get_role(role_id)
            if config.unfit(role) or out_of_reach(guild, role):
                continue
            left = None
            if item["places"]:
                left = max(0, item["places"] - await self.store.holders(role_id))
            offers.append({**item, "role": role, "left": left, "owned": has_role(member, role_id)})
        return offers

    def check_open(self, member, config):
        self.service.check_takes_part(member, config)
        if config.shop_waits(self.bot):
            raise ShopError("The shop is not open yet. Staff still have to choose who takes part.")

    # ------------------------------------------------------------------ buying

    @operation
    async def buy(self, member, role_id: int, price: int, days: int) -> dict:
        """Price and days are what the member saw, so that nobody pays more than they agreed to."""
        config, guild = await self.service.config(), member.guild
        async with self.service.lock(member.id):
            self.check_open(member, config)
            role = guild.get_role(role_id)
            if has_role(member, role_id):
                raise ShopError("You already have this role.")
            async with self._reserving:
                item = self.items.get(role_id)
                if item is None or config.unfit(role) or out_of_reach(guild, role):
                    raise ShopError("This role is no longer for sale.")
                if (item["price"], item["days"]) != (price, days):
                    raise ShopError("This offer has just changed. Open the shop again to see the new one.")
                if item["places"] and await self.store.holders(role_id, member.id) >= item["places"]:
                    raise ShopError("This role is sold out.")
                # Left over when staff took the role away by hand.
                before = await self.store.bought(member.id, role_id)
                now = int(time.time())
                expires_at = now + days * DAY if days else 0
                purchase = await self.store.reserve(member.id, role_id, price, now, expires_at)
            try:
                balance = await self.economy.take(member, price)
            except InsufficientFunds:
                await self.store.end(purchase)
                currency = await self.service.currency()
                missing = price - await self.economy.balance(member)
                raise ShopError(
                    f"You need {currency.text(missing)} more in your wallet." if missing > 0 else
                    "You do not have enough."
                ) from None
            await self.store.note_paid(purchase)
            for old in before:
                await self.store.end(old["id"])
            await self.store.count_flow("shop", -price)
            await self.store.record("buy", member.id, -price, role.name)
            try:
                await self._give(member, role, purchase, config)
            except ShopError as error:
                await self._pay_back(purchase, member.id, price, role.name)
                raise ShopError(f"{error.message} You got your coins back.") from error
        return {"role": role, "balance": balance, "expires_at": expires_at}

    async def grant(self, member, role, days: int, config) -> int:
        """Give a role that an item contains. Returns its end, or 0. The member's lock is held already."""
        before = await self.store.bought(member.id, role.id)
        if has_role(member, role.id) and not any(row["expires_at"] for row in before):
            return 0  # They have it for good.
        now = int(time.time())
        starts = max([now, *(row["expires_at"] for row in before if has_role(member, role.id))])
        expires_at = starts + days * DAY if days else 0
        purchase = await self.store.reserve(member.id, role.id, 0, now, expires_at)
        await self.store.note_paid(purchase)
        try:
            await self._give(member, role, purchase, config)
        except ShopError:
            await self.store.end(purchase)
            raise
        for old in before:
            await self.store.end(old["id"])
        return expires_at

    async def _give(self, member, role, purchase: int, config):
        problem = config.unfit(role) or out_of_reach(member.guild, role)
        if problem:
            raise ShopError(problem)
        try:
            if not has_role(member, role.id):
                await member.add_roles(role, reason="Economy: bought in the shop")
        except discord.HTTPException as error:
            raise ShopError(f"Discord did not accept the role (error {error.status}, code {error.code}).") from error
        except UNREACHABLE as error:
            raise ShopError("Discord could not be reached.") from error
        await self.store.note_given(purchase)

    async def take(self, member, role):
        """Take a role away. Nothing to do when the member or the role is gone."""
        if member is None or role is None or not has_role(member, role.id):
            return
        if role.managed:
            raise ShopError(f"@{role.name} is managed by Discord or an integration, so it cannot be taken away.")
        if problem := out_of_reach(member.guild, role):
            raise ShopError(problem)
        try:
            await member.remove_roles(role, reason="Economy: the purchase ended")
        except discord.NotFound:
            pass
        except discord.HTTPException as error:
            raise ShopError(f"Discord did not take @{role.name} away (error {error.status}, code {error.code}).") \
                from error
        except UNREACHABLE as error:
            raise ShopError("Discord could not be reached.") from error

    async def _pay_back(self, purchase: int, user_id: int, price: int, role_name: str):
        if price:  # A role from an item had no price of its own.
            await self.economy.add(user_id, price)
            await self.store.count_flow("shop", price)
        await self.store.end(purchase)
        await self.store.record("refund", user_id, price, role_name)

    @operation
    async def end(self, purchase_id: int, refund: bool):
        """Staff end a purchase, with or without giving the coins back."""
        guild = self.service.require_guild()
        row = await self.store.purchase(purchase_id)
        if row is None:
            raise ShopError("That purchase has already ended.", 404)
        async with self.service.lock(row["user_id"]):
            if await self.store.purchase(purchase_id) is None:
                raise ShopError("That purchase has already ended.", 404)
            await self.take(guild.get_member(row["user_id"]), guild.get_role(row["role_id"]))
            name = self._name(row["role_id"])
            if refund:
                await self._pay_back(purchase_id, row["user_id"], row["price"], name)
            else:
                await self.store.end(purchase_id)
                await self.store.record("ended", row["user_id"], 0, name)

    # ------------------------------------------------------------- every minute

    async def look_after(self, guild) -> list[str]:
        """End what has run out, and give roles that are missing. Returns what Discord refused."""
        config, refused = await self.service.config(), []
        for row in await self.store.purchases():
            if self.service.stopping:
                break
            member, role = guild.get_member(row["user_id"]), guild.get_role(row["role_id"])
            over = 0 < row["expires_at"] <= time.time()
            # Discord takes all roles from whoever leaves. A role that is
            # missing although they stayed was taken away by staff.
            missing = member is not None and role is not None and (
                not row["given_at"] or (member.joined_at and member.joined_at.timestamp() > row["given_at"])
            )
            if not over and not (missing and config.takes_part(member) and not config.shop_waits(self.bot)):
                continue
            async with self.service.lock(row["user_id"]):
                now = await self.store.purchase(row["id"])
                if now is None or now["given_at"] != row["given_at"]:
                    continue  # Somebody was faster.
                try:
                    if over:
                        await self.take(member, role)
                        await self.store.end(row["id"])
                        await self.store.record("expired", row["user_id"], 0, self._name(row["role_id"]))
                    else:
                        await self._give(member, role, row["id"], config)
                except ShopError as error:
                    if over or row["given_at"]:
                        refused.append(error.message)
                    else:
                        await self._pay_back(row["id"], row["user_id"], row["price"], role.name)
        return refused
