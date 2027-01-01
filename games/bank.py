"""Taking bets and paying winnings. The only place that touches anybody's coins.

Each step is written down before and after coins move, as described in store.py.
"""

import time
from dataclasses import dataclass

from .catalog import GAMES
from .coins import EconomyError, InsufficientFunds
from .errors import GameError
from .store import DAY


@dataclass
class Bet:
    id: int
    user_id: int
    game: str
    stake: int
    open: bool = True


class Bank:
    def __init__(self, service):
        self.service, self.log = service, service.log
        self.store, self.economy = service.store, service.economy
        self._left: set[int] = set()    # Rounds to end once the coins are there.

    async def start(self):
        """Find every bet of a game that the bot stopped in."""
        for row in await self.store.open_rounds():
            if row["moving"] > 0:
                detail = f"The bot stopped while it took {row['moving']:,} as a bet"
            elif row["moving"] < 0:
                detail = f"The bot stopped while it paid {-row['moving']:,}"
            else:
                self._left.add(row["id"])
                continue
            await self.store.unsure(row["id"], detail)
            self.log.warning("A round of %s by %s was interrupted. See History on the Games page.", row["game"],
                             row["user_id"])
        await self.catch_up()

    async def catch_up(self):
        """End these rounds. Where the Economy plugin keeps the coins, it can start after this one."""
        for round_id in sorted(self._left):
            if not self.economy.there:
                return
            self._left.discard(round_id)
            row = await self.store.round(round_id)
            bet = Bet(row["id"], row["user_id"], row["game"], row["stake"])
            if row["worth"] is None:
                await self.refund(bet, "The bot restarted")
            else:
                await self.settle(bet, row["worth"], "The bot restarted", capped=False)

    async def waiting(self) -> int:
        """How many bets cannot end without the coins."""
        return len(self._left) + await self.store.paid_tickets()

    # ------------------------------------------------------------ what is allowed

    async def room(self, member, config) -> int | None:
        """How much a member can still lose today, or None without a limit."""
        own = await self.store.own(member.id)
        limits = [limit for limit in (config.loss_day, own["daily"]) if limit]
        return max(0, min(limits) - await self.store.lost_today(member.id)) if limits else None

    async def check(self, member, game: str, amount: int, config, *, more: bool = False):
        """`more` is for what has no lowest and highest bet: adding to one that was allowed, and lottery tickets."""
        currency = await self.service.currency()
        if not config.may_bet(member):
            role = member.guild.get_role(config.bet_role_id)
            raise GameError(f"Only members with {role.mention} can play for {currency.name}." if role else
                            "The role members need to bet no longer exists. Staff have to choose another one.")
        own = await self.store.own(member.id)
        if own["break_until"] > time.time():
            raise GameError(f"You are taking a break from betting until <t:{own['break_until']}:f>.")
        if not more:
            if amount < config.bet_min:
                raise GameError(f"The lowest bet is {currency.text(config.bet_min)}.")
            if amount > config.highest(game):
                raise GameError(f"The highest bet here is {currency.text(config.highest(game))}.")
        room = await self.room(member, config)
        if room is not None and amount > room:
            raise GameError(
                "You have reached your limit for losses in 24 hours. Take a break and come back later." if not room else
                f"That could take you above your limit for losses in 24 hours. You can still bet "
                f"{currency.text(room)}.")

    # ------------------------------------------------------------------ moving coins

    async def _take(self, member, amount: int):
        try:
            await self.economy.take(member, amount)
        except InsufficientFunds:
            currency, have = await self.service.currency(), await self.economy.balance(member)
            raise GameError(f"You only have {currency.text(have)}.") from None
        except EconomyError as error:
            raise GameError(str(error)) from None

    async def open(self, member, game: str, amount: int) -> Bet:
        """Take a bet. Whoever calls this gives it back or settles it, whatever happens."""
        async with self.service.lock(member.id):
            await self.check(member, game, amount, await self.service.config())
            round_id = await self.store.begin(member.id, game, amount)
            try:
                await self._take(member, amount)
            except GameError:
                await self.store.drop(round_id)
                raise
            await self.store.staked(round_id)
        return Bet(round_id, member.id, game, amount)

    async def more(self, member, bet: Bet, amount: int):
        """Add to a running bet, for a double or a split."""
        async with self.service.lock(member.id):
            await self.check(member, bet.game, amount, await self.service.config(), more=True)
            await self.store.move(bet.id, amount)
            try:
                await self._take(member, amount)
            except GameError:
                await self.store.move(bet.id, 0)
                raise
            await self.store.staked(bet.id)
            bet.stake += amount

    async def buy(self, member, draw_id: int, count: int, config):
        """Lottery tickets. All those of a member for one draw are a single round."""
        amount = count * config.ticket_price
        async with self.service.lock(member.id):
            own = next((row for row in await self.store.tickets(draw_id) if row["user_id"] == member.id), None)
            have = own["tickets"] if own else 0
            if have + count > config.ticket_most:
                left = max(0, config.ticket_most - have)
                raise GameError(f"Each member can have up to {config.ticket_most:,} tickets for a draw. " + (
                    f"You can still buy {left:,}." if left else "You have all of yours."))
            await self.check(member, "lottery", amount, config, more=True)
            if own:
                round_id = own["id"]
                await self.store.move(round_id, amount)
            else:
                round_id = await self.store.begin(member.id, "lottery", amount)
            try:
                await self._take(member, amount)
            except GameError:
                await (self.store.move(round_id, 0) if own else self.store.drop(round_id))
                raise
            await self.store.bought(round_id, draw_id, count)
            return have + count

    async def settle(self, bet: Bet, payout: int, detail: str = "", *, capped: bool = True) -> int:
        """End a bet and pay what came back, including the stake. Returns what was paid."""
        if not bet.open:
            return 0
        bet.open = False
        limit = (await self.service.config()).win_max
        if capped and limit:
            payout = min(payout, max(limit, bet.stake))
        result = "won" if payout > bet.stake else "push" if payout == bet.stake else "lost"
        if not await self._pay(bet, payout, result, detail):
            return payout
        await self.store.count(bet.user_id, bet.game, won=result == "won", lost=result == "lost", staked=bet.stake,
                               returned=payout, times=payout * 100 // bet.stake if bet.stake else 0)
        return payout

    async def refund(self, bet: Bet, detail: str):
        """As if it had never happened."""
        if bet.open:
            bet.open = False
            await self._pay(bet, bet.stake, "refund", detail)

    async def _pay(self, bet: Bet, payout: int, result: str, detail: str) -> bool:
        """Returns whether the round is over. Without the coins, it stays open until they are back."""
        if payout and not self.economy.there:
            await self.store.later(bet.id, None if result == "refund" else payout)
            self._left.add(bet.id)
            return False
        if payout:
            await self.store.move(bet.id, -payout)
            try:
                await self.economy.add(bet.user_id, payout)
            except EconomyError as error:
                # Only for accounts that cannot have a wallet, so there is nobody to pay.
                self.log.warning("A payout in %s was refused: %s", GAMES[bet.game].name, error)
        await self.store.finish(bet.id, payout, result, detail[:200])
        return True

    async def reward(self, member, game: str, amount: int, most_a_day: int,
                     detail: str = "Right answers") -> int:
        """Coins without a bet, up to a limit in 24 hours."""
        async with self.service.lock(member.id):
            if most_a_day:
                amount = min(amount, most_a_day - await self.store.rewards_today(member.id, game))
            if amount <= 0 or not self.economy.there:
                return 0
            round_id = await self.store.begin(member.id, game, 0)
            await self._pay(Bet(round_id, member.id, game, 0), amount, "won", detail)
            return amount

    # ------------------------------------------------------------------ own limits

    async def set_daily(self, user_id: int, amount: int) -> dict:
        """A lower limit counts at once, a higher one after a day, so that nobody raises it in the heat of a game."""
        async with self.service.lock(user_id):
            own = await self.store.own(user_id)
            if amount and (not own["daily"] or amount <= own["daily"]):
                own |= {"daily": amount, "next_daily": 0, "next_at": 0}
            elif own["daily"] and amount != own["daily"]:
                own |= {"next_daily": amount, "next_at": int(time.time()) + DAY}
            await self.store.set_own(user_id, own)
            return own

    async def take_break(self, user_id: int, days: int) -> dict:
        async with self.service.lock(user_id):
            own = await self.store.own(user_id)
            own["break_until"] = max(own["break_until"], int(time.time()) + days * DAY)
            await self.store.set_own(user_id, own)
            return own
