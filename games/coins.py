"""Doppler's wallets, where there are any: they came with plugin API 2.2, and not every Doppler has them."""

from dopplerbot.plugins import api

EconomyError = getattr(api, "EconomyError", None) or type("EconomyError", (Exception,), {})
InsufficientFunds = getattr(api, "InsufficientFunds", None) or type("InsufficientFunds", (EconomyError,), {})

MISSING = "This version of Doppler has no server coins, so games are played just for fun."


class NoWallets:
    """Nobody has anything here, and nobody can get or lose anything."""

    async def currency(self) -> dict:
        return {"symbol": "", "name": "coins"}

    async def balance(self, member) -> int:
        return 0

    async def take(self, member, amount: int):
        raise EconomyError(MISSING)

    async def add(self, member, amount: int):
        raise EconomyError(MISSING)


def wallets(ctx):
    """Those of this bot, and whether there are any."""
    economy = getattr(ctx, "economy", None)
    return (economy, True) if economy is not None else (NoWallets(), False)
