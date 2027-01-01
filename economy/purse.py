"""A member's coins: the wallet, which Doppler keeps, and the bank, which this plugin keeps.

Whoever changes a bank balance holds the member's lock. Moving coins between
the two touches two databases, so it is written down first.
"""

from dopplerbot.plugins.api import InsufficientFunds

from .errors import ShopError
from .guard import operation


class Purse:
    def __init__(self, service):
        self.service, self.store, self.economy = service, service.store, service.economy

    async def start(self):
        for row in await self.store.pending():
            # The bot stopped within a moment, and nobody can tell on which side of it.
            await self.store.record("interrupted", row["user_id"], row["amount"],
                                    "an item" if row["item_id"] else "the bank")
            steps = [("DELETE FROM pending WHERE id = ?", row["id"])]
            if row["from_stock"]:
                steps.append(("UPDATE goods SET stock = stock + ? WHERE id = ?", row["from_stock"], row["item_id"]))
            await self.store.atomic(*steps)

    async def total(self, member) -> int:
        return await self.economy.balance(member) + await self.store.banked(member.id)

    async def room(self, member, config) -> int | None:
        """How many more coins a member may have, or None without a limit."""
        return max(0, config.max_coins - await self.total(member)) if config.max_coins else None

    async def credit(self, member, amount: int, kind: str, config) -> int:
        """Give new coins. Returns how many it were, which the limit may reduce."""
        room = await self.room(member, config)
        amount = amount if room is None else min(amount, room)
        if amount > 0:
            await self.economy.add(member, amount)
            await self.store.count_flow(kind, amount)
        return max(0, amount)

    async def fine(self, member, amount: int, kind: str) -> int:
        """Take coins, first from the wallet and then from the bank. Returns how many there were."""
        left = amount
        while left and (cash := min(left, await self.economy.balance(member))):
            try:
                await self.economy.take(member, cash)
            except InsufficientFunds:
                continue  # Spent in the meantime. Look again.
            left -= cash
        if left and (banked := min(left, await self.store.banked(member.id))):
            await self.change_bank(member.id, -banked)
            left -= banked
        if amount > left:
            await self.store.count_flow(kind, left - amount)
        return amount - left

    async def change_bank(self, user_id: int, by: int):
        await self.store.atomic(
            ("INSERT OR IGNORE INTO bank (user_id, balance) VALUES (?, 0)", user_id),
            ("UPDATE bank SET balance = balance + ? WHERE user_id = ?", by, user_id),
        )

    @operation
    async def deposit(self, member, amount: int | None) -> dict:
        """Without an amount, everything."""
        config = await self.service.config()
        if not config.bank:
            raise ShopError("There is no bank on this server.")
        self.service.check_takes_part(member, config)
        async with self.service.lock(member.id):
            have = await self.economy.balance(member)
            amount = have if amount is None else amount
            if not amount:
                raise ShopError("Your wallet is empty.")
            note = await self.store.begin(member.id, amount)
            try:
                await self.economy.take(member, amount)
            except InsufficientFunds:
                await self.store.atomic(("DELETE FROM pending WHERE id = ?", note))
                raise ShopError(f"You only have {(await self.service.currency()).text(have)} in your wallet.") from None
            await self.store.atomic(
                ("INSERT OR IGNORE INTO bank (user_id, balance) VALUES (?, 0)", member.id),
                ("UPDATE bank SET balance = balance + ? WHERE user_id = ?", amount, member.id),
                ("DELETE FROM pending WHERE id = ?", note),
            )
            return {"amount": amount, **await self.both(member)}

    @operation
    async def withdraw(self, member, amount: int | None) -> dict:
        """Also works while the bank is turned off, so that nobody loses access to their coins."""
        async with self.service.lock(member.id):
            have = await self.store.banked(member.id)
            amount = have if amount is None else amount
            if not have:
                raise ShopError("You have nothing in the bank.")
            if amount > have:
                raise ShopError(f"You only have {(await self.service.currency()).text(have)} in the bank.")
            note = await self.store.begin(member.id, amount)
            await self.change_bank(member.id, -amount)
            await self.economy.add(member, amount)
            await self.store.atomic(("DELETE FROM pending WHERE id = ?", note))
            return {"amount": amount, **await self.both(member)}

    async def both(self, member) -> dict:
        return {"wallet": await self.economy.balance(member), "bank": await self.store.banked(member.id)}
