"""The server's coins, wherever they are.

Some versions of Doppler have wallets for all plugins, since plugin API 2.2. On
the others, the Economy plugin keeps them, and that can be turned off, updated
or started after this one at any moment.
"""

from dopplerbot.plugins import api

EconomyError = getattr(api, "EconomyError", None) or type("EconomyError", (Exception,), {})
InsufficientFunds = getattr(api, "InsufficientFunds", None) or type("InsufficientFunds", (EconomyError,), {})

MISSING = "Your server has no coins yet. Install the Economy plugin and turn it on first."


class Coins:
    def __init__(self, plugin):
        self._bot, self._doppler = plugin.bot, getattr(plugin.ctx, "economy", None)

    @property
    def _wallets(self):
        if self._doppler is not None:
            return self._doppler
        economy = self._bot.plugins.loaded.get("economy")
        return getattr(economy.instance, "wallets", None) if economy else None

    @property
    def there(self) -> bool:
        return self._wallets is not None

    def _need(self):
        if (wallets := self._wallets) is None:
            raise EconomyError("The server's coins are not there right now. Try again later.")
        return wallets

    async def currency(self) -> dict:
        return await self._wallets.currency() if self.there else {"symbol": "", "name": "coins"}

    async def balance(self, member) -> int:
        return await self._wallets.balance(member) if self.there else 0

    async def take(self, member, amount: int) -> int:
        wallets = self._need()
        try:
            return await wallets.take(member, amount)
        except getattr(wallets, "InsufficientFunds", InsufficientFunds) as error:
            raise InsufficientFunds(str(error)) from None

    async def add(self, member, amount: int) -> int:
        return await self._need().add(member, amount)
