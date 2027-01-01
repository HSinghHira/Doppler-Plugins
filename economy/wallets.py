"""Everybody's wallet: Doppler's, or this plugin's own where Doppler has none.

Doppler has had wallets for all plugins since plugin API 2.2, but not every
version of it. Our own have the same methods, and other plugins find them as
`wallets` on this plugin.
"""

import asyncio

from dopplerbot.plugins import api

# Whether Doppler leaves wallets, and what the coins are called, to this plugin.
OWN = getattr(api, "EconomyAccess", None) is None

EconomyError = getattr(api, "EconomyError", None) or type("EconomyError", (Exception,), {})
InsufficientFunds = getattr(api, "InsufficientFunds", None) or type("InsufficientFunds", (EconomyError,), {})


class OwnWallets:
    """Amounts are whole numbers, and nobody has less than nothing."""

    InsufficientFunds = InsufficientFunds   # For other plugins, which cannot import it.

    def __init__(self, bot, db, settings):
        self._bot, self._db, self._settings = bot, db, settings
        # Looking and changing is one step, so that nobody spends the same coins twice.
        self._lock = asyncio.Lock()

    def _id(self, member) -> int:
        known = self._bot.get_user(member) if isinstance(member, int) else member
        if getattr(known, "bot", False):
            raise EconomyError("Bots have no coins.")
        return member if isinstance(member, int) else member.id

    @staticmethod
    def _checked(amount: int) -> int:
        if int(amount) <= 0:
            raise ValueError("The amount must be above zero.")
        return int(amount)

    async def _read(self, user_id: int) -> int:
        row = await self._db.fetchone("SELECT balance FROM wallets WHERE user_id = ?", (user_id,))
        return row[0] if row else 0

    async def _write(self, *balances: tuple[int, int]):
        """All of them or none."""
        await self._db.executemany("INSERT OR REPLACE INTO wallets (user_id, balance) VALUES (?, ?)", balances)

    async def balance(self, member) -> int:
        return await self._read(self._id(member))

    async def add(self, member, amount: int) -> int:
        user_id, amount = self._id(member), self._checked(amount)
        async with self._lock:
            after = await self._read(user_id) + amount
            await self._write((user_id, after))
            return after

    async def _less(self, user_id: int, amount: int) -> int:
        have = await self._read(user_id)
        if have < amount:
            raise InsufficientFunds(f"Needed {amount}, has {have}.")
        return have - amount

    async def take(self, member, amount: int) -> int:
        user_id, amount = self._id(member), self._checked(amount)
        async with self._lock:
            after = await self._less(user_id, amount)
            await self._write((user_id, after))
            return after

    async def transfer(self, sender, recipient, amount: int):
        giver, taker, amount = self._id(sender), self._id(recipient), self._checked(amount)
        if giver == taker:
            raise ValueError("Nobody can pay themselves.")
        async with self._lock:
            await self._write((giver, await self._less(giver, amount)), (taker, await self._read(taker) + amount))

    async def set(self, member, amount: int) -> int:
        user_id, amount = self._id(member), max(0, int(amount))
        async with self._lock:
            await self._write((user_id, amount))
        return amount

    async def top(self, limit: int | None = 10) -> list[dict]:
        """Everybody who has some, richest first."""
        rows = await self._db.fetchall(
            "SELECT user_id, balance FROM wallets WHERE balance > 0 ORDER BY balance DESC, user_id LIMIT ?",
            (-1 if limit is None else limit,))
        return [{"user_id": user_id, "balance": balance} for user_id, balance in rows]

    async def currency(self) -> dict:
        values = await self._settings.all()
        return {"symbol": values["currency_symbol"].strip(), "name": values["currency_name"].strip() or "coins"}


def wallets(ctx):
    return OwnWallets(ctx.bot, ctx.db, ctx.settings) if OWN else ctx.economy


async def move_to_doppler(store, economy, log):
    """After an update to a Doppler with wallets, the coins in ours go there."""
    moved = 0
    for user_id, balance in await store.left_wallets():
        note = await store.take_wallet(user_id, balance)
        if balance:
            try:
                await economy.add(user_id, balance)
                moved += 1
            except EconomyError:
                pass    # A bot, which cannot use them anyway.
        await store.atomic(("DELETE FROM pending WHERE id = ?", note))
    if moved:
        log.info("Moved the coins of %s members into Doppler's own wallets.", moved)
