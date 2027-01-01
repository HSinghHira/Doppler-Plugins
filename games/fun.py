"""Rounds without coins. To the tables it looks like the bank, but nobody's wallet is touched.

A round always starts with 100, so that what comes back is the multiplier in hundredths.
"""

from .bank import Bet

BASE = 100


class Fun:
    def __init__(self, service):
        self.store = service.store

    async def open(self, member, game: str, amount: int) -> Bet:
        return Bet(0, member.id, game, amount)

    async def more(self, member, bet: Bet, amount: int):
        bet.stake += amount

    async def settle(self, bet: Bet, payout: int, detail: str = "", *, capped: bool = True) -> int:
        """Write the round down. There is no highest win, because nothing is paid."""
        if not bet.open:
            return 0
        bet.open = False
        result = "won" if payout > bet.stake else "push" if payout == bet.stake else "lost"
        await self.store.add(bet.user_id, bet.game, result, detail[:200])
        await self.store.count(bet.user_id, bet.game, won=result == "won", lost=result == "lost",
                               times=payout * 100 // bet.stake)
        return payout

    async def refund(self, bet: Bet, detail: str):
        """As if it had never happened."""
        bet.open = False
