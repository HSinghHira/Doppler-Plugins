"""Work, crime, activities of your own, robbing, role income and boosts."""

import random
import time

from dopplerbot.plugins.api import InsufficientFunds

from .access import MAX_COINS, has_role
from .errors import ShopError
from .guard import operation
from .replies import MAX_LENGTH, MAX_REPLIES, choose, fill_in

MAX_ACTIVITIES = 12          # Work and crime included.
MAX_ROLES = 25
MAX_WAIT = 43_200            # Minutes, which is 30 days.
MAX_HOURS = 720
BOOST = (10, 1000)           # Percent.
NUMBERS = {
    "wait": (1, MAX_WAIT), "low": (0, MAX_COINS), "high": (0, MAX_COINS), "fail": (0, 100),
    "fine_low": (0, MAX_COINS), "fine_high": (0, MAX_COINS),
}


def ready_at(at: int, seconds: int) -> int | None:
    """When something may be done again, or None for now. A clock that was wrong never blocks anybody for long."""
    now = time.time()
    return at + seconds if at <= now < at + seconds else None


class Income:
    def __init__(self, service):
        self.service, self.store, self.purse = service, service.store, service.purse
        self.activities: dict[int, dict] = {}
        self.incomes: dict[int, dict] = {}
        self.boosts: dict[int, int] = {}

    async def start(self):
        self.activities = await self.store.activities()
        self.incomes, self.boosts = await self.store.incomes(), await self.store.boosts()

    def problems(self, guild, config) -> list[str]:
        found = []
        if any(guild.get_role(role_id) is None for role_id in (*self.incomes, *self.boosts)):
            found.append("A role with income or a boost no longer exists. Remove it under Earning.")
        if config.rob and not config.bank:
            found.append("Members can rob each other, but have no bank to protect their coins. Turn it on in Settings.")
        return found

    # ----------------------------------------------------------------- boosts

    async def boosted(self, member, amount: int) -> int:
        """Of several roles the best one counts. A boost from an item comes on top."""
        role = max((percent for role_id, percent in self.boosts.items() if has_role(member, role_id)), default=100)
        item, _ = await self.store.effect(member.id, "boost")
        return amount * min(role * (item or 100), BOOST[1] * 100) // 10_000

    # ------------------------------------------------------------- activities

    def find(self, text: str) -> dict:
        """An activity by ID or name, as somebody typed it."""
        wanted = text.strip().casefold()
        for activity in self.activities.values():
            if wanted in (str(activity["id"]), activity["name"].casefold()):
                return activity
        raise ShopError("There is no such activity.", 404)

    def by_key(self, key: str) -> dict:
        return next(activity for activity in self.activities.values() if activity["key"] == key)

    def offered(self) -> list[dict]:
        """Activities that staff made and turned on."""
        return [activity for activity in self.activities.values() if activity["active"] and not activity["key"]]

    @operation
    async def do(self, member, activity_id: int) -> dict:
        config, activity = await self.service.config(), self.activities.get(activity_id)
        if activity is None or not activity["active"]:
            raise ShopError("That is turned off on this server.")
        self.service.check_takes_part(member, config)
        what = f"activity:{activity_id}"
        async with self.service.lock(member.id):
            if again := ready_at(await self.store.did(member.id, what), activity["wait"] * 60):
                raise ShopError(f"You need a break first. Come back <t:{again}:R>.")
            await self.store.note_did(member.id, what, int(time.time()))
            won = random.random() * 100 >= activity["fail"]  # noqa: S311
            if won:
                amount = random.randint(activity["low"], activity["high"])  # noqa: S311
                amount = await self.purse.credit(member, await self.boosted(member, amount), "activities", config)
            else:
                amount = random.randint(activity["fine_low"], activity["fine_high"])  # noqa: S311
                if activity["fine_percent"]:
                    amount = await self.purse.total(member) * amount // 100
                amount = await self.purse.fine(member, amount, "activities")
        currency = await self.service.currency()
        text = fill_in(choose(activity, won), currency.text(amount), member, activity["name"])
        return {"won": won, "amount": amount, "text": text, "again": int(time.time()) + activity["wait"] * 60}

    @operation
    async def put(self, raw: dict):
        """Add an activity, or change the one with this ID."""
        old = self.activities.get(raw.get("id") or 0)
        if raw.get("id") and old is None:
            raise ShopError("That activity no longer exists.", 404)
        if old is None and len(self.activities) >= MAX_ACTIVITIES:
            raise ShopError(f"There can be up to {MAX_ACTIVITIES} activities.")
        new = {"id": old["id"] if old else 0, "key": old["key"] if old else ""}
        name = raw.get("name")
        if not isinstance(name, str) or not 1 <= len(name := " ".join(name.split())) <= 32:
            raise ShopError("The name must have 1 to 32 characters.")
        if any(one["name"].casefold() == name.casefold() and one is not old for one in self.activities.values()):
            raise ShopError("There is already an activity with this name.")
        new["name"] = old["name"] if new["key"] else name
        for key, (low, high) in NUMBERS.items():
            value = raw.get(key)
            if type(value) is not int or not low <= value <= high:
                raise ShopError(f"Each number must be a whole one. '{key}' goes from {low:,} to {high:,}.")
            new[key] = value
        for key in ("active", "fine_percent", "defaults"):
            if not isinstance(raw.get(key), bool):
                raise ShopError(f"'{key}' must be on or off.")
            new[key] = raw[key]
        if new["low"] > new["high"] or new["fine_low"] > new["fine_high"]:
            raise ShopError("The lowest number cannot be above the highest.")
        if new["fine_percent"] and new["fine_high"] > 100:
            raise ShopError("A fine can be 100 percent at most.")
        for key in ("wins", "losses"):
            new[key] = self._texts(raw.get(key))
        await self.store.save_activity(new)
        self.activities = await self.store.activities()

    @staticmethod
    def _texts(raw) -> list[str]:
        if not isinstance(raw, list) or not all(isinstance(text, str) for text in raw):
            raise ShopError("The replies must be a list of texts.")
        texts = [" ".join(text.split()) for text in raw if text.strip()]
        if len(texts) > MAX_REPLIES or any(len(text) > MAX_LENGTH for text in texts):
            raise ShopError(f"There can be {MAX_REPLIES} replies of up to {MAX_LENGTH} characters.")
        try:
            "".join(texts).encode()
        except UnicodeEncodeError:
            raise ShopError("A reply contains characters that cannot be saved.") from None
        return texts

    @operation
    async def remove(self, activity_id: int):
        activity = self.activities.get(activity_id)
        if activity is None:
            raise ShopError("That activity no longer exists.", 404)
        if activity["key"]:
            raise ShopError("Work and crime can be turned off, but not removed.")
        await self.store.remove_activity(activity_id)
        self.activities = await self.store.activities()

    # ---------------------------------------------------------------- robbing

    @operation
    async def rob(self, robber, victim) -> dict:
        config = await self.service.config()
        if not config.rob:
            raise ShopError("Robbing is turned off on this server.")
        self.service.check_takes_part(robber, config)
        if victim.bot or victim.id == robber.id:
            raise ShopError("Choose another member. Bots have no coins." if victim.bot else "You cannot rob yourself.")
        if not config.takes_part(victim):
            raise ShopError("This member does not take part.")
        if immune := config.rob_immune_role_id:
            if has_role(robber, immune):
                raise ShopError("You stay out of robbing, so you cannot rob anybody.")
            if has_role(victim, immune):
                raise ShopError("This member stays out of robbing.")
        currency, now = await self.service.currency(), int(time.time())
        async with self.service.both_locks(robber.id, victim.id):
            if again := ready_at(await self.store.did(robber.id, "rob"), config.rob_wait * 3600):
                raise ShopError(f"Lie low for a while. You can try again <t:{again}:R>.")
            safe = ready_at(await self.store.did(victim.id, "robbed"), config.rob_safe * 3600)
            if safe := max(safe or 0, (await self.store.effect(victim.id, "shield"))[1]):
                raise ShopError(f"This member is protected until <t:{safe}:f>.")
            least, cash = currency.text(config.rob_least), await self.service.economy.balance(victim)
            if await self.purse.total(robber) < config.rob_least:
                raise ShopError(f"You need at least {least}, or a fine would not hurt you.")
            if cash < config.rob_least:
                raise ShopError(f"There are less than {least} in this wallet. It is not worth it.")
            room = await self.purse.room(robber, config)
            if room == 0:
                raise ShopError("You cannot carry any more coins.")
            await self.store.note_did(robber.id, "rob", now)
            if random.random() * 100 < config.rob_fail:  # noqa: S311
                fine = await self.purse.total(robber) * config.rob_fine // 100
                fine = await self.purse.fine(robber, fine, "rob")
                await self.store.record("caught", robber.id, -fine, other_id=victim.id)
                return {"won": False, "amount": fine}
            amount = max(1, cash * random.randint(1, config.rob_share) // 100)  # noqa: S311
            amount = amount if room is None else min(amount, room)
            try:
                await self.service.economy.transfer(victim, robber, amount)
            except InsufficientFunds:
                raise ShopError("The wallet was emptied just before you got there.") from None
            await self.store.note_did(victim.id, "robbed", now)
            await self.store.record("rob", robber.id, amount, other_id=victim.id)
        return {"won": True, "amount": amount}

    # ------------------------------------------------------------ role income

    @operation
    async def collect(self, member) -> dict:
        """Pay what is due. Returns each role with its coins, and when there is more."""
        config = await self.service.config()
        self.service.check_takes_part(member, config)
        mine = {role_id: income for role_id, income in self.incomes.items() if has_role(member, role_id)}
        if not mine:
            raise ShopError("None of your roles has an income.")
        paid, later = [], []
        async with self.service.lock(member.id):
            for role_id, income in mine.items():
                if again := ready_at(await self.store.did(member.id, f"role:{role_id}"), income["hours"] * 3600):
                    later.append(again)
                    continue
                paid.append((role_id, await self._pay(member, role_id, income, config)))
                later.append(int(time.time()) + income["hours"] * 3600)
        if not paid:
            raise ShopError(f"You already collected everything. There is more <t:{min(later)}:R>.")
        return {"paid": paid, "again": min(later)}

    async def _pay(self, member, role_id: int, income: dict, config) -> int:
        await self.store.note_did(member.id, f"role:{role_id}", int(time.time()))
        return await self.purse.credit(member, income["amount"], "income", config)

    async def pay_all(self, guild, config):
        """Every minute, if nobody has to collect it."""
        for role_id, income in list(self.incomes.items()):
            paid = await self.store.all_who_did(f"role:{role_id}")
            for member in list(guild.members):
                if self.service.stopping:
                    return
                if not has_role(member, role_id) or not config.takes_part(member) \
                        or ready_at(paid.get(member.id, 0), income["hours"] * 3600):
                    continue
                async with self.service.lock(member.id):
                    if not ready_at(await self.store.did(member.id, f"role:{role_id}"), income["hours"] * 3600):
                        await self._pay(member, role_id, income, config)

    def _role(self, role_id: int, among: dict):
        role = self.service.require_guild().get_role(role_id)
        if role is None or role.is_default():
            raise ShopError("That role does not exist or cannot be used here.", 404)
        if role_id not in among and len(among) >= MAX_ROLES:
            raise ShopError(f"There can be up to {MAX_ROLES} roles.")

    @operation
    async def set_income(self, role_id: int, amount: int, hours: int):
        self._role(role_id, self.incomes)
        await self.store.set_income(role_id, amount, hours)
        self.incomes = await self.store.incomes()

    @operation
    async def set_boost(self, role_id: int, percent: int):
        self._role(role_id, self.boosts)
        await self.store.set_boost(role_id, percent)
        self.boosts = await self.store.boosts()

    @operation
    async def forget_role(self, table: str, role_id: int):
        if role_id not in (self.incomes if table == "incomes" else self.boosts):
            raise ShopError("That role is no longer on the list.", 404)
        await self.store.remove_role(table, role_id)
        self.incomes, self.boosts = await self.store.incomes(), await self.store.boosts()
