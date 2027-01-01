"""Items, trading, work, crime, robbing, the bank, role income and staff tools."""

import asyncio
import random
import time
from datetime import timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT
from test_economy import DAY, Harness, Interaction, Member

from dopplerbot.plugins import api

PLAIN = {
    "name": "Ring", "icon": "💍", "description": "", "reply": "", "price": 50, "sell_price": 0, "stock": -1, "most": 0,
    "use_wait": 0, "need_role_id": "0", "listed": True, "instant": False, "tradable": True, "reusable": False,
    "effects": [],
}
ACTIVITY = {
    "name": "Fish", "active": True, "wait": 60, "low": 10, "high": 10, "fail": 0, "fine_low": 0, "fine_high": 0,
    "fine_percent": False, "defaults": True, "wins": [], "losses": [],
}


class Advanced(Harness):
    items = property(lambda self: self.service.items)
    income = property(lambda self: self.service.income)
    purse = property(lambda self: self.service.purse)

    async def make(self, *effects, **options):
        return await self.items.put({**PLAIN, **options, "effects": [{"chance": 100, **one} for one in effects]})

    async def give(self, member, item_id, number=1):
        await self.items.hand_out(member, item_id, number)

    async def count(self, member, item_id):
        return (await self.store.owned(member.id, item_id))[0]

    async def banked(self, member):
        return await self.store.banked(member.id)

    async def wait(self, hours):
        by = int(hours * 3600)
        await self.store.db.execute("UPDATE did SET at = at - ?", (by,))
        await self.store.db.execute("UPDATE effects SET until = until - ?", (by,))
        await self.store.db.execute("UPDATE inventory SET used_at = used_at - ?", (by,))


@pytest.fixture(params=["doppler", "own"])
async def eco(doppler, http, request):
    """With Doppler's wallets, and with our own."""
    if request.param == "own":
        request.getfixturevalue("without_coins")
    harness = Advanced(doppler, http)
    doppler.install(ROOT / "economy")
    await harness.load()
    return harness


@pytest.fixture
def luck(monkeypatch):
    """Decides what chance says: the share for random(), and whether randint() is low or high."""
    fixed = SimpleNamespace(roll=0.5, high=False)
    monkeypatch.setattr(random, "random", lambda: fixed.roll)
    monkeypatch.setattr(random, "randint", lambda low, high: high if fixed.high else low)
    return fixed


# ------------------------------------------------------------------- update


async def test_update_from_the_first_version(doppler, http):
    """Shops, purchases and settings of 1.x stay as they are."""
    eco = Advanced(doppler, http)
    doppler.install(ROOT / "economy")
    await eco.load()
    module = type(eco.store).__module__
    first = __import__("sys").modules[module].MIGRATIONS[0]
    tables = [row[0] for row in await eco.store.db.fetchall(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
    await eco.store.db.executescript("".join(f"DROP TABLE {name};" for name in tables) + first
                                     + "PRAGMA user_version = 1;")
    now = int(time.time())
    await eco.store.db.execute("INSERT INTO items VALUES (?, 100, 'Shiny', 7, 3)", (eco.gold.id,))
    await eco.store.db.execute("INSERT INTO purchases VALUES (1, ?, ?, 100, 1, ?, ?, ?)",
                               (eco.robin.id, eco.gold.id, now, now + DAY, now))
    await eco.store.db.execute("INSERT INTO daily VALUES (?, ?, 4)", (eco.robin.id, now - DAY))
    await eco.store.db.execute("INSERT INTO history VALUES (1, ?, 'staff', ?, 0, 5, 'give')", (now, eco.robin.id))
    await eco.set(chat_min=7, chat_max=7)
    await eco.wallets.add(eco.robin, 40)

    assert await eco.registry.reload("economy"), eco.registry.errors
    eco.service._task.cancel()
    assert eco.service.shop.items[eco.gold.id]["price"] == 100
    assert (await eco.call("GET", "/purchases"))["total"] == 1
    assert (await eco.call("GET", "/history"))["entries"][0]["text"] == "The dashboard gave coins to Robin"
    assert (await eco.service.claim_daily(eco.robin))["streak"] == 5
    await eco.say(eco.kim)
    assert await eco.has(eco.kim) == 7 and await eco.has(eco.robin) == 40 + 140
    assert [one["key"] for one in eco.income.activities.values() if one["active"]] == ["work"]
    config = await eco.service.config()
    assert not (config.bank or config.rob or config.income_auto or config.start_coins or config.max_coins)


# --------------------------------------------------------------------- bank


async def test_bank(eco):
    assert "no bank" in (await eco.command("bank deposit", eco.robin, amount=5)).last
    await eco.set(bank=True)
    await eco.wallets.add(eco.robin, 100)
    assert "only have" in (await eco.command("bank deposit", eco.robin, amount=101)).last
    assert "Bank: **60** coins" in (await eco.command("bank deposit", eco.robin, amount=60)).last
    assert (await eco.has(eco.robin), await eco.banked(eco.robin)) == (40, 60)
    await eco.command("bank deposit", eco.robin)
    assert "empty" in (await eco.command("bank deposit", eco.robin)).last
    assert "only have" in (await eco.command("bank withdraw", eco.robin, amount=101)).last
    await eco.set(bank=False)  # What is inside stays within reach.
    assert "Wallet: **100**" in (await eco.command("bank withdraw", eco.robin)).last
    assert "nothing" in (await eco.command("bank withdraw", eco.robin)).last
    assert await eco.store.pending() == []


async def test_bank_at_the_same_time(eco):
    await eco.set(bank=True)
    await eco.wallets.add(eco.robin, 100)
    await asyncio.gather(*(eco.purse.deposit(eco.robin, 40) for _ in range(5)), return_exceptions=True)
    assert (await eco.has(eco.robin), await eco.banked(eco.robin)) == (20, 80)
    await asyncio.gather(*(eco.purse.withdraw(eco.robin, 30) for _ in range(5)), return_exceptions=True)
    assert (await eco.has(eco.robin), await eco.banked(eco.robin)) == (80, 20)


async def test_leaderboard_counts_the_bank(eco):
    await eco.set(bank=True)
    for member, wallet, bank in ((eco.robin, 10, 90), (eco.kim, 50, 0)):
        await eco.wallets.add(member, wallet)
        if bank:
            await eco.purse.change_bank(member.id, bank)
    data = await eco.call("GET", "/members")
    assert [(row["name"], row["total"]) for row in data["members"]] == [("Robin", 100), ("Kim", 50)]
    assert data["coins"] == 150
    assert (await eco.call("GET", "/members?sort=wallet"))["members"][0]["name"] == "Kim"
    assert (await eco.call("GET", "/members?sort=bank"))["total"] == 1
    await eco.call("GET", "/members?sort=name", status=400)
    assert "**90**" in (await eco.command("richest", eco.kim, by="bank")).embed.description
    shown = (await eco.command("balance", eco.robin)).embed
    assert [field.value for field in shown.fields] == ["**10** coins", "**90** coins", "**100** coins"]


# ----------------------------------------------------------- work and crime


async def test_work(eco, luck):
    did = await eco.command("work", eco.robin)
    assert "**50** coins" in did.embed.description and did.options["ephemeral"] is False
    again = await eco.command("work", eco.robin)
    assert "break" in again.last and again.options["ephemeral"]
    await eco.wait(1)
    luck.high = True
    await eco.command("work", eco.robin)
    assert await eco.has(eco.robin) == 200
    assert "turned off" in (await eco.command("crime", eco.robin)).last


async def test_crime_takes_fines_from_the_bank_too(eco, luck):
    crime = eco.income.by_key("crime")
    await eco.call("POST", "/activities", {**crime, "active": True, "fail": 100, "fine_low": 50, "fine_high": 50,
                                           "defaults": False, "losses": ["{name} trips. {amount}!"]})
    await eco.wallets.add(eco.robin, 20)
    await eco.purse.change_bank(eco.robin.id, 180)
    eco.robin.display_name = "**Robin** {amount}"
    did = await eco.command("crime", eco.robin)
    assert did.embed.description == r"\*\*Robin\*\* {amount} trips. **100** coins!"
    assert (await eco.has(eco.robin), await eco.banked(eco.robin)) == (0, 100)
    await eco.command("crime", eco.kim)  # Nothing to lose.
    assert await eco.has(eco.kim) == 0


async def test_activities_of_your_own(eco, luck):
    data = await eco.call("POST", "/activities", {**ACTIVITY, "wins": ["You catch {amount}."]})
    fish = data["activities"][-1]
    assert "**10** coins" in (await eco.command("activity", eco.robin, name="fish")).embed.description
    assert "no such" in (await eco.command("activity", eco.robin, name="Dig")).last
    found = await eco.bot.get_cog("EconomyCog")._complete_activity(Interaction(eco.robin, eco.general), "FI")
    assert [(one.name, one.value) for one in found] == [("Fish", str(fish["id"]))]
    for change, words in (({"low": 20}, "lowest"), ({"wait": 0}, "wait"), ({"fail": True}, "fail"),
                          ({"name": " "}, "name"), ({"name": "work"}, "already"), ({"wins": "x"}, "list"),
                          ({"wins": ["x" * 301]}, "300"),
                          ({"fine_percent": True, "fine_high": 101}, "100 percent"), ({"active": 1}, "on or off"),
                          ({"losses": ["\ud800"]}, "cannot be saved"), ({"id": 99}, "no longer")):
        status = 404 if "id" in change else 400
        refused = await eco.call("POST", "/activities", {**ACTIVITY, "name": "Dig", **change}, status)
        assert words in refused["message"], change
    changed = await eco.call("POST", "/activities", {**fish, "name": "Angle"})
    assert changed["activities"][-1]["name"] == "Angle"
    await eco.call("POST", "/activities/delete", {"id": 1}, 400)
    assert len((await eco.call("POST", "/activities/delete", {"id": fish["id"]}))["activities"]) == 2


async def test_boosts(eco, luck):
    await eco.set(chat_min=10, chat_max=10)
    for role, percent in ((eco.gold, 150), (eco.vip, 200)):
        await eco.call("POST", "/boosts", {"id": str(role.id), "percent": percent})
    await eco.call("POST", "/boosts", {"id": str(eco.gold.id), "percent": 5}, 400)
    eco.robin.roles += [eco.gold, eco.vip]
    await eco.say(eco.robin)
    assert await eco.has(eco.robin) == 20  # The best role, not both.
    potion = await eco.make({"kind": "boost", "percent": 300, "hours": 1})
    await eco.give(eco.robin, potion, 3)
    await eco.items.use(eco.robin, potion, 2)
    _, until = await eco.store.effect(eco.robin.id, "boost")
    assert until == pytest.approx(time.time() + 7200, abs=5)
    await eco.command("work", eco.robin)
    assert await eco.has(eco.robin) == 20 + 300
    assert "Earns 600%" in (await eco.command("balance", eco.robin)).embed.description
    other = await eco.make({"kind": "boost", "percent": 120, "hours": 1}, name="Tea")
    await eco.give(eco.robin, other)
    with pytest.raises(Exception, match="Use this afterwards"):
        await eco.items.use(eco.robin, other)
    assert await eco.count(eco.robin, other) == 1
    await eco.wait(3)
    await eco.command("work", eco.robin)
    assert await eco.has(eco.robin) == 320 + 100
    await eco.call("POST", "/boosts/delete", {"id": str(eco.vip.id)})
    await eco.call("POST", "/boosts/delete", {"id": str(eco.vip.id)}, 404)


# ------------------------------------------------------------------ robbing


async def test_robbing(eco, luck):
    assert "turned off" in (await eco.command("rob", eco.robin, member=eco.kim)).last
    await eco.set(rob=True)
    assert "no bank" in (await eco.call("GET", "/overview"))["problems"][0]
    assert "at least" in (await eco.command("rob", eco.robin, member=eco.kim)).last
    await eco.wallets.add(eco.robin, 200)
    assert "not worth it" in (await eco.command("rob", eco.robin, member=eco.kim)).last
    await eco.wallets.add(eco.kim, 1000)
    for member, words in ((eco.robin, "yourself"), (eco.guild.me, "Bots")):
        assert words in (await eco.command("rob", eco.robin, member=member)).last
    luck.high = True
    done = await eco.command("rob", eco.robin, member=eco.kim)
    assert "got away with **300** coins" in done.last and done.options["allowed_mentions"].users == [eco.kim]
    assert (await eco.has(eco.robin), await eco.has(eco.kim)) == (500, 700)
    assert "Lie low" in (await eco.command("rob", eco.robin, member=eco.kim)).last
    await eco.wallets.add(eco.admin, 500)
    assert "protected until" in (await eco.command("rob", eco.admin, member=eco.kim)).last
    await eco.wait(12)
    luck.roll = 0.1
    assert "was caught and paid **100** coins" in (await eco.command("rob", eco.robin, member=eco.kim)).last
    assert (await eco.has(eco.robin), await eco.has(eco.kim)) == (400, 700)
    mine = (await eco.call("GET", f"/history?show=rob&member={eco.kim.id}"))["entries"]
    assert [(entry["text"], entry["amount"]) for entry in mine] == [
        ("Robin was caught robbing Kim", 0), ("Robin robbed Kim", -300)]


async def test_staying_out_of_robbing(eco, luck):
    await eco.set(rob=True, bank=True, rob_immune_role_id=eco.vip)
    for member in (eco.robin, eco.kim):
        await eco.wallets.add(member, 500)
    eco.kim.roles.append(eco.vip)
    assert "stays out" in (await eco.command("rob", eco.robin, member=eco.kim)).last
    assert "You stay out" in (await eco.command("rob", eco.kim, member=eco.robin)).last
    eco.kim.roles.clear()
    shield = await eco.make({"kind": "shield", "hours": 2})
    await eco.give(eco.kim, shield)
    await eco.items.use(eco.kim, shield)
    assert "protected until" in (await eco.command("rob", eco.robin, member=eco.kim)).last
    await eco.command("bank deposit", eco.kim)
    await eco.wait(3)
    assert "not worth it" in (await eco.command("rob", eco.robin, member=eco.kim)).last
    await eco.command("bank withdraw", eco.kim)
    assert "got away" in (await eco.command("rob", eco.robin, member=eco.kim)).last


async def test_robbing_each_other_at_once(eco, luck):
    await eco.set(rob=True, bank=True)
    for member in (eco.robin, eco.kim):
        await eco.wallets.add(member, 1000)
    async with asyncio.timeout(5):
        await asyncio.gather(eco.income.rob(eco.robin, eco.kim), eco.income.rob(eco.kim, eco.robin),
                             return_exceptions=True)
    assert await eco.has(eco.robin) + await eco.has(eco.kim) == 2000


# -------------------------------------------------------------- role income


async def test_collecting_role_income(eco):
    assert "None of your roles" in (await eco.command("collect", eco.robin)).last
    await eco.command("economy-admin income", eco.admin, role=eco.gold, amount=50, hours=24)
    await eco.call("POST", "/incomes", {"id": str(eco.vip.id), "amount": 5, "hours": 1})
    eco.robin.roles += [eco.gold, eco.vip]
    assert "**50** coins" in (await eco.command("collect", eco.robin)).last
    assert "already collected" in (await eco.command("collect", eco.robin)).last
    await eco.wait(1)
    await eco.command("collect", eco.robin)
    assert await eco.has(eco.robin) == 60
    await eco.service.tick()
    assert await eco.has(eco.robin) == 60  # Only automatic when it is turned on.
    await eco.command("economy-admin income", eco.admin, role=eco.gold, amount=0)
    assert [row["name"] for row in (await eco.call("GET", "/earning"))["incomes"]] == ["VIP"]
    await eco.call("POST", "/incomes", {"id": "77", "amount": 5, "hours": 1}, 404)


async def test_automatic_role_income(eco):
    await eco.set(income_auto=True)
    await eco.income.set_income(eco.gold.id, 50, 24)
    eco.robin.roles.append(eco.gold)
    for _ in range(3):
        await eco.service.tick()
    assert (await eco.has(eco.robin), await eco.has(eco.kim)) == (50, 0)
    eco.robin.roles.clear()  # Giving the role away and back pays nothing extra.
    eco.robin.roles.append(eco.gold)
    await eco.service.tick()
    assert await eco.has(eco.robin) == 50
    await eco.wait(24)
    await eco.service.tick()
    assert await eco.has(eco.robin) == 100


# -------------------------------------------------------------------- items


async def test_buying_items(eco):
    ring = await eco.make(stock=3, most=2, description="Shiny")
    await eco.wallets.add(eco.robin, 500)
    shop = await eco.command("shop", eco.robin)
    assert "💍 **Ring** · **50** · 3 left" in shop.embed.description and "Shiny" in shop.embed.description
    shop.view.choose._values = [f"item:{ring}"]
    asked = await eco.press(shop.view, shop.view.choose, eco.robin)
    assert "You can have 2 at most" in asked.embed.description
    assert "You bought 1 × 💍 Ring" in (await eco.press(shop.view, shop.view.confirm, eco.robin)).last
    assert "2 of these at most" in (await eco.command("buy", eco.robin, what="ring", amount=2)).last
    assert "You bought" in (await eco.command("buy", eco.robin, what=f"item:{ring}", amount=1)).last
    assert "sold out" not in (await eco.command("shop", eco.robin)).embed.description
    assert (await eco.command("shop", eco.robin)).view is None  # Nothing left that Robin may buy.
    await eco.wallets.add(eco.kim, 500)
    assert "Only 1 left" in (await eco.command("buy", eco.kim, what="ring", amount=2)).last
    await eco.command("buy", eco.kim, what="ring")
    assert "sold out" in (await eco.command("buy", eco.admin, what="ring")).last
    assert await eco.has(eco.robin) == 400 and await eco.count(eco.robin, ring) == 2
    assert "**Ring** × 2" in (await eco.command("inventory", eco.kim, member=eco.robin)).embed.description
    assert "#1** Robin · 2" in (await eco.command("item top", eco.kim, item="Ring")).embed.description
    assert "not for sale" in (await eco.command("buy", eco.kim, what="Crown")).last


async def test_the_last_one_is_sold_once(eco):
    ring = await eco.make(stock=1)
    for member in (eco.robin, eco.kim):
        await eco.wallets.add(member, 50)
    await asyncio.gather(*(eco.items.buy(member, ring, 50) for member in (eco.robin, eco.kim)), return_exceptions=True)
    assert await eco.count(eco.robin, ring) + await eco.count(eco.kim, ring) == 1
    assert await eco.has(eco.robin) + await eco.has(eco.kim) == 50
    assert eco.items.goods[ring]["stock"] == 0


async def test_who_cannot_pay_leaves_the_stock_alone(eco):
    ring = await eco.make(stock=5)
    with pytest.raises(Exception, match="You need"):
        await eco.items.buy(eco.robin, ring, 50, 2)
    with pytest.raises(Exception, match="price has just changed"):
        await eco.items.buy(eco.robin, ring, 40)
    assert eco.items.goods[ring]["stock"] == 5 and await eco.store.pending() == []


async def test_only_members_with_a_role_may_buy(eco):
    await eco.make(need_role_id=str(eco.vip.id))
    await eco.wallets.add(eco.robin, 100)
    shop = await eco.command("shop", eco.robin)
    assert "only for" in shop.embed.description and shop.view is None
    assert "Only members with" in (await eco.command("buy", eco.robin, what="Ring")).last
    eco.robin.roles.append(eco.vip)
    assert "You bought" in (await eco.command("buy", eco.robin, what="Ring")).last


async def test_an_interrupted_purchase_gives_the_stock_back(eco):
    ring = await eco.make(stock=5)
    note = await eco.store.begin(eco.robin.id, 100, ring, 2)
    await eco.store.atomic(("UPDATE goods SET stock = 3 WHERE id = ?", ring),
                           ("UPDATE pending SET from_stock = 2 WHERE id = ?", note))
    assert await eco.registry.reload("economy")
    eco.service._task.cancel()
    assert eco.items.goods[ring]["stock"] == 5 and await eco.store.pending() == []
    (entry,) = (await eco.call("GET", "/history?show=shop"))["entries"]
    assert "100 coins of Robin were on the way" in entry["text"] and entry["amount"] == 0


async def test_selling_back(eco):
    ring = await eco.make(sell_price=20, stock=0)
    await eco.give(eco.robin, ring, 3)
    assert "only have 3" in (await eco.command("item sell", eco.robin, item="Ring", amount=4)).last
    assert "**40** coins" in (await eco.command("item sell", eco.robin, item="Ring", amount=2)).last
    assert await eco.has(eco.robin) == 40 and eco.items.goods[ring]["stock"] == 2
    other = await eco.make(name="Crown")
    await eco.give(eco.robin, other)
    assert "does not take" in (await eco.command("item sell", eco.robin, item="Crown")).last
    with pytest.raises(Exception, match="more than it costs"):
        await eco.make(name="Trick", sell_price=51)


async def test_using_a_role_item(eco):
    pass_id = await eco.make({"kind": "role", "role_id": str(eco.gold.id), "days": 7}, name="Pass")
    await eco.give(eco.robin, pass_id, 3)
    eco.robin.role_error = fakes.forbidden()
    assert "did not accept" in (await eco.command("item use", eco.robin, item="Pass")).last
    assert await eco.count(eco.robin, pass_id) == 3 and await eco.store.purchases() == []
    eco.robin.role_error = None
    assert eco.gold.mention in (await eco.command("item use", eco.robin, item="Pass")).last
    await eco.command("item use", eco.robin, item="Pass")
    (row,) = await eco.store.purchases()
    assert row["expires_at"] == pytest.approx(time.time() + 14 * DAY, abs=5) and row["price"] == 0
    await eco.later(14)
    await eco.service.tick()
    assert eco.gold not in eco.robin.roles
    eco.robin.roles.append(eco.gold)
    assert "already have" in (await eco.command("item use", eco.robin, item="Pass")).last
    eco.robin.roles.clear()
    await eco.command("item use", eco.robin, item="Pass")
    (row,) = (await eco.call("GET", "/purchases"))["purchases"]
    await eco.call("POST", "/purchases/end", {"id": row["id"], "refund": True})
    assert eco.robin.roles == [] and await eco.has(eco.robin) == 0


async def test_using_other_effects(eco, luck):
    ring = await eco.make()
    box = await eco.make(
        {"kind": "coins", "low": 5, "high": 9}, {"kind": "item", "item_id": ring, "number": 2},
        {"kind": "take_role", "role_id": str(eco.gold.id)}, name="Box", reply="{name} opens the {item}.",
    )
    eco.robin.roles.append(eco.gold)
    await eco.give(eco.robin, box, 2)
    used = (await eco.command("item use", eco.robin, item="Box")).last
    assert "Robin opens the Box." in used and "**5** coins" in used and "2 × Ring" in used
    assert eco.robin.roles == [] and await eco.count(eco.robin, ring) == 2 and await eco.has(eco.robin) == 5
    assert "nice to have" in (await eco.command("item use", eco.robin, item="Ring")).last
    passes = await eco.make({"kind": "request"}, name="Pass")
    await eco.give(eco.robin, passes, 2)
    assert "one by one" in (await eco.command("item use", eco.robin, item="Pass", amount=2)).last
    assert "do not have" in (await eco.command("item use", eco.kim, item="Box")).last
    ticket = await eco.make({"kind": "coins", "low": 5, "high": 5, "chance": 1}, name="Ticket", use_wait=60,
                            reusable=True)
    await eco.give(eco.robin, ticket)
    luck.high = True  # Above the chance.
    assert "Nothing happened" in (await eco.command("item use", eco.robin, item="Ticket")).last
    assert "use this again" in (await eco.command("item use", eco.robin, item="Ticket")).last
    await eco.wait(1)
    await eco.command("item use", eco.robin, item="Ticket")
    assert await eco.count(eco.robin, ticket) == 1
    with pytest.raises(Exception, match="Box contains this item"):
        await eco.items.remove(ring)


async def test_items_used_right_away(eco):
    drink = await eco.make({"kind": "role", "role_id": str(eco.gold.id), "days": 0}, name="Drink", instant=True)
    await eco.wallets.add(eco.robin, 200)
    eco.robin.role_error = fakes.forbidden()
    assert "in your inventory" in (await eco.command("buy", eco.robin, what="Drink")).last
    assert await eco.count(eco.robin, drink) == 1
    eco.robin.role_error = None
    assert eco.gold.mention in (await eco.command("buy", eco.robin, what="Drink")).last
    assert "already have" in (await eco.command("buy", eco.robin, what="Drink")).last
    assert await eco.has(eco.robin) == 100


async def test_requests_to_staff(eco):
    desk = eco.guild.channel("desk")
    await eco.set(request_channel_id=desk)
    emoji = await eco.make({"kind": "request"}, name="Emoji")
    await eco.give(eco.robin, emoji, 2)
    await eco.command("item use", eco.robin, item="Emoji", note="A @everyone cat")
    await eco.command("item use", eco.robin, item="Emoji")
    assert desk.messages[0].buttons == ["Done", "Give the item back"]
    assert "@everyone" not in desk.messages[0].embed.description and "cat" in desk.messages[0].embed.description
    rows = (await eco.call("GET", "/requests"))["requests"]
    assert [row["note"] for row in rows] == ["A @everyone cat", ""]

    async def press(user, action, request):
        interaction = Interaction(user, desk)
        interaction.type = discord.InteractionType.component
        interaction.data = {"custom_id": f"economy:request:{action}:{request['id']}"}
        for listener in eco.bot.extra_events["on_interaction"]:
            await listener(interaction)
        return interaction.last

    assert "Manage Server" in await press(eco.robin, "done", rows[0])
    assert "Done" in await press(eco.admin, "done", rows[0])
    assert desk.messages[0].buttons == [] and "Emoji** is done" in eco.robin.letters[0]
    assert "already took care" in await press(eco.admin, "refuse", rows[0])
    await eco.call("POST", "/requests/close", {"id": rows[1]["id"], "give_back": True})
    assert await eco.count(eco.robin, emoji) == 1 and "back" in eco.robin.letters[1]
    assert (await eco.call("GET", "/requests"))["total"] == 0
    assert (await eco.call("GET", "/requests?done=1"))["total"] == 2
    await eco.call("POST", "/requests/close", {"id": 99, "give_back": True}, 404)


async def test_trading(eco):
    ring = await eco.make()
    await eco.give(eco.robin, ring, 2)
    offered = await eco.command("item offer", eco.robin, member=eco.kim, item="Ring", price=30, amount=2)
    assert "offers you 2 ×" in offered.last
    view = offered.view

    async def press(item, user):
        interaction = Interaction(user, eco.general)
        interaction.data = {"custom_id": item.custom_id}
        if await view.interaction_check(interaction):
            try:
                await item.callback(interaction)
            except Exception as error:
                await view.on_error(interaction, error, item)
        return interaction.last

    assert "not for you" in await press(view.accept, eco.admin)
    assert "not for you" in await press(view.accept, eco.robin)
    assert "do not have enough" in await press(view.accept, eco.kim)
    await eco.wallets.add(eco.kim, 30)
    assert "got 2 ×" in await press(view.accept, eco.kim)
    assert await press(view.accept, eco.kim) is None
    assert (await eco.has(eco.robin), await eco.has(eco.kim), await eco.count(eco.kim, ring)) == (30, 0, 2)

    view = (await eco.command("item offer", eco.kim, member=eco.robin, item="Ring")).view
    await eco.give(eco.kim, ring, -2)
    assert "no longer there" in await press(view.accept, eco.robin)
    assert "took the offer back" in await press(view.decline, eco.kim)
    fixed = await eco.make(name="Medal", tradable=False)
    await eco.give(eco.robin, fixed)
    for member, item, words in ((eco.kim, "Medal", "cannot be passed"), (eco.robin, "Ring", "already have it"),
                                (eco.guild.me, "Ring", "Bots")):
        assert words in (await eco.command("item offer", eco.robin, member=member, item=item)).last


async def test_staff_and_items(eco):
    sold = await eco.command("economy-admin item-add", eco.admin, name="Star", price=5, role=eco.gold, days=3)
    assert "**5** coins" in sold.last
    star = eco.items.find("star")["id"]
    assert "already an item" in (await eco.command("economy-admin item-add", eco.admin, name="star", price=5)).last
    assert "now has 2" in (await eco.command("economy-admin item-give", eco.admin, member=eco.robin, item="Star",
                                             amount=2)).last
    assert "only have 2" in (await eco.command("economy-admin item-take", eco.admin, member=eco.robin, item="Star",
                                               amount=3)).last
    data = await eco.call("POST", "/inventory", {"id": str(eco.robin.id), "item_id": star, "number": -1})
    assert data["items"] == [{"id": star, "name": "Star", "icon": "", "number": 1}]
    info = (await eco.command("item info", eco.robin, item="Star")).embed.description
    assert "gives you" in info and "for 3 days" in info
    assert "confirm" in (await eco.command("economy-admin item-remove", eco.admin, item="Star")).last
    assert "deleted" in (await eco.command("economy-admin item-remove", eco.admin, item="Star", confirm=True)).last
    assert await eco.count(eco.robin, star) == 0


async def test_items_that_cannot_be_saved(eco):
    staff = eco.guild.role("Mod", permissions=discord.Permissions(kick_members=True).value)
    for change, words in (
        ({"name": ""}, "name"), ({"name": "x" * 51}, "50"), ({"price": 0}, "price"), ({"stock": -2}, "stock"),
        ({"listed": 1}, "on or off"), ({"need_role_id": "77"}, "does not exist"), ({"need_role_id": 5}, "valid role"),
        ({"effects": [{"kind": "nuke"}]}, "no such effect"), ({"effects": [1]}, "no such effect"),
        ({"effects": [{"kind": "request", "chance": 0}]}, "chance"), ({"instant": True}, "needs an effect"),
        ({"effects": [{"kind": "role", "chance": 100, "days": 0, "role_id": str(staff.id)}]}, "Kick Members"),
        ({"effects": [{"kind": "coins", "chance": 100, "low": 9, "high": 5}]}, "lowest"),
        ({"effects": [{"kind": "item", "chance": 100, "item_id": 9, "number": 1}]}, "does not exist"),
        ({"effects": [{"kind": "shield", "chance": 100, "hours": 1}] * 2}, "only have one"),
        ({"description": "\ud800"}, "cannot be saved"), ({"effects": [{"kind": "request", "chance": 1}] * 11}, "10"),
    ):
        assert words in (await eco.call("POST", "/items", {**PLAIN, **change}, 400))["message"], change
    await eco.call("POST", "/items", {**PLAIN, "id": 9}, 404)
    data = await eco.call("POST", "/items", {
        **PLAIN, "effects": [{"kind": "role", "chance": 50, "days": 1, "role_id": str(eco.gold.id)}]})
    (good,) = data["goods"]
    assert good["effects"][0]["role_id"] == str(eco.gold.id) and good["owners"] == 0
    await eco.call("POST", "/items", good)  # What the page got can be sent back.
    eco.guild.roles.remove(eco.gold)
    assert "no longer exists" in (await eco.call("GET", "/overview"))["problems"][0]
    assert (await eco.call("POST", "/items/delete", {"id": good["id"]}))["goods"] == []


# -------------------------------------------------------------------- staff


async def test_coins_for_new_members(eco):
    await eco.service.tick()
    await eco.set(start_coins=100)
    await eco.service.tick()
    assert await eco.has(eco.robin) == 0
    new = Member(eco.guild, "Ada")
    new.joined_at = discord.utils.utcnow() + timedelta(seconds=2)
    eco.guild.members.append(new)
    for _ in range(2):
        await eco.service.tick()
    assert await eco.has(new) == 100
    new.joined_at += timedelta(seconds=5)  # Leaving and coming back pays nothing.
    assert await eco.registry.reload("economy")
    eco.service._task.cancel()
    await eco.service.tick()
    assert await eco.has(new) == 100


async def test_maximum(eco, luck):
    await eco.set(max_coins=120, bank=True)
    await eco.purse.change_bank(eco.robin.id, 90)
    await eco.command("work", eco.robin)
    await eco.command("daily", eco.robin)
    assert (await eco.has(eco.robin), await eco.banked(eco.robin)) == (30, 90)
    await eco.wallets.add(eco.kim, 50)
    assert "cannot carry" in (await eco.command("pay", eco.kim, member=eco.robin, amount=1)).last
    await eco.call("POST", "/coins", {"id": str(eco.robin.id), "action": "give", "amount": 500})
    assert await eco.has(eco.robin) == 530  # Staff can go beyond it.


async def test_staff_change_bank_and_roles(eco):
    body = {"id": str(eco.robin.id), "action": "give", "amount": 50, "bank": True}
    assert await eco.call("POST", "/coins", body) == {"balance": 50}
    await eco.call("POST", "/coins", {**body, "action": "take", "amount": 60}, 400)
    assert await eco.call("POST", "/coins", {**body, "action": "set", "amount": 20}) == {"balance": 20}
    await eco.call("POST", "/coins", {**body, "bank": "yes"}, 400)
    eco.robin.roles.append(eco.gold)
    eco.kim.roles.append(eco.gold)
    given = await eco.command("economy-admin give-role", eco.admin, role=eco.gold, amount=10)
    assert "2 members" in given.last and "**20** coins" in given.last
    taken = await eco.call("POST", "/coins/role", {"id": str(eco.gold.id), "action": "take", "amount": 25})
    assert taken == {"members": 2, "coins": 35} and await eco.banked(eco.robin) == 5
    everybody = await eco.call("POST", "/coins/role", {"id": str(eco.guild.id), "action": "give", "amount": 1})
    assert everybody["members"] == 3


async def test_starting_over_and_forgetting(eco):
    ring = await eco.make()
    gone = Member(eco.guild, "Gone")
    for member in (eco.robin, gone):
        await eco.wallets.add(member, 10)
        await eco.purse.change_bank(member.id, 5)
        await eco.store.atomic(*eco.items._move(member.id, ring, 1))
    stats = await eco.call("GET", "/statistics")
    assert (stats["gone_members"], stats["gone_coins"], stats["wallets"], stats["bank"]) == (1, 15, 10, 5)
    assert await eco.call("POST", "/forget", {}) == {"forgotten": 1}
    assert await eco.has(gone) == 0 and await eco.store.inventory(gone.id) == {}
    await eco.call("POST", "/reset", {"confirm": True, "items": True})
    assert await eco.count(eco.robin, ring) == 0 and await eco.has(eco.robin) == 10
    await eco.call("POST", "/reset", {"confirm": True})
    assert await eco.has(eco.robin) == 0 and await eco.store.bank() == {}


async def test_statistics(eco, luck):
    await eco.command("work", eco.robin)
    await eco.make()
    await eco.command("buy", eco.robin, what="Ring")
    flows = {flow["kind"]: (flow["plus"], flow["minus"]) for flow in (await eco.call("GET", "/statistics"))["flows"]}
    assert flows == {"activities": (50, 0), "items": (0, 50)}
    shown = (await eco.command("economy-admin stats", eco.admin)).embed
    assert "Work and activities" in shown.fields[-1].value


async def test_history_in_a_channel(eco):
    log = eco.guild.channel("log")
    await eco.service.change(eco.robin, "give", 1)
    await eco.set(log_channel_id=log)
    await eco.service.tick()
    assert log.messages == []  # Only what happens from now on.
    eco.robin.display_name = "*Robin* @everyone"
    await eco.service.change(eco.robin, "give", 5)
    log.send_error = fakes.forbidden()
    await eco.service.tick()
    assert "did not accept the history" in (await eco.call("GET", "/overview"))["problems"][0]
    log.send_error = None
    await eco.service.tick()
    await eco.service.tick()
    (message,) = log.messages
    assert r"gave coins to \*Robin\*" in message.embed.description and message.embed.description.endswith(": +5")
    assert "@everyone" not in message.embed.description
    for _ in range(45):
        await eco.store.record("staff", eco.kim.id, 1, "give")
    for _ in range(3):
        await eco.service.tick()
    assert [message.embed.description.count("\n") + 1 for message in log.messages[1:]] == [40, 5]


async def test_suggestions_while_typing(eco):
    cog = eco.bot.get_cog("EconomyCog")
    ring = await eco.make()
    hidden = await eco.make(name="Secret ring", listed=False)
    await eco.sell(eco.gold)
    await eco.give(eco.robin, hidden)
    member, staff = Interaction(eco.robin, eco.general), Interaction(eco.admin, eco.general)
    assert [one.value for one in await cog._complete_offer(member, "")] == [f"role:{eco.gold.id}", f"item:{ring}"]
    assert [one.value for one in await cog._complete_item(member, "ring")] == [str(ring)]
    assert len(await cog._complete_item(staff, "ring")) == 2
    assert [one.name for one in await cog._complete_own(member, "")] == ["💍 Secret ring (1)"]


async def test_items_wait_for_verifier_like_the_shop(eco):
    ring = await eco.make({"kind": "role", "role_id": str(eco.gold.id), "days": 0})
    await eco.give(eco.robin, ring)
    await eco.wallets.add(eco.robin, 100)
    eco.registry.manifests["verifier"] = SimpleNamespace(id="verifier")
    for name, arguments in (("buy", {"what": "Ring"}), ("item use", {"item": "Ring"})):
        assert "not open yet" in (await eco.command(name, eco.robin, **arguments)).last
    assert eco.robin.roles == []
    del eco.registry.manifests["verifier"]


# ------------------------------------------------------------------- wallets


async def test_coins_move_when_doppler_gets_wallets(doppler, http):
    if not hasattr(api, "EconomyAccess"):
        pytest.skip("This Doppler has no wallets.")
    eco = Advanced(doppler, http)
    doppler.install(ROOT / "economy")
    await eco.load()
    # What the plugin had kept while Doppler had none.
    await eco.store.db.execute("INSERT INTO wallets VALUES (?, 70), (?, 0), (?, 5)",
                               (eco.robin.id, eco.kim.id, eco.guild.me.id))
    await eco.wallets.add(eco.robin, 30)
    for _ in range(2):
        await eco.registry.unload("economy")
        await eco.load()
        assert await eco.has(eco.robin) == 100 and await eco.has(eco.kim) == 0
        assert not await eco.store.left_wallets() and not await eco.store.pending()


async def test_own_wallets_refuse_what_makes_no_sense(doppler, http, without_coins):
    eco = Advanced(doppler, http)
    doppler.install(ROOT / "economy")
    await eco.load()
    await eco.wallets.add(eco.robin, 50)
    for action in (eco.wallets.add, eco.wallets.take):
        for amount in (0, -5):
            with pytest.raises(ValueError):
                await action(eco.robin, amount)
    with pytest.raises(ValueError):
        await eco.wallets.transfer(eco.robin, eco.robin, 5)
    with pytest.raises(Exception, match="Bots"):
        await eco.wallets.add(eco.guild.me, 5)
    # Two at once cannot spend the same coins.
    results = await asyncio.gather(*(eco.wallets.take(eco.robin, 30) for _ in range(5)), return_exceptions=True)
    assert [result for result in results if not isinstance(result, Exception)] == [20]
    await eco.wallets.transfer(eco.robin.id, eco.kim, 20)
    assert await eco.wallets.top() == [{"user_id": eco.kim.id, "balance": 20}]
