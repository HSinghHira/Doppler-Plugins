import asyncio
import json
import time
from datetime import timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

from dopplerbot import database
from dopplerbot.plugins import api
from economy.money import Currency

FIXTURE = ROOT / "tests" / "fixtures" / "economy.json"
DAY = 86_400


class Member(fakes.Member):
    voice = None
    display_avatar = SimpleNamespace(url="https://cdn.example/a.png")

    def __init__(self, guild, name, **options):
        super().__init__(guild, name, **options)
        self.name, self.letters = name.lower(), []

    async def send(self, content, **options):
        self.letters.append(content)

    async def remove_roles(self, role, *, reason):
        await asyncio.sleep(0)
        if self.role_error:
            raise self.role_error
        self.roles.remove(role)


class Interaction(fakes.Interaction):
    embed = None

    async def _send(self, content=None, *, embed=None, **options):
        self.embed, self.options = embed, options
        await super()._send(content, **options)


class Harness:
    """Drives Economy through messages, commands, buttons and endpoints."""

    def __init__(self, doppler, http):
        self.doppler, self._http = doppler, http
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self.guild.name, self.guild.me.bot = "The Den", True
        self.guild.voice_channels, self.guild.afk_channel = [], None
        self.guild.me.roles = [self.guild.role("Doppler", position=9)]
        self.guild.me.guild_permissions = discord.Permissions(manage_roles=True)
        self.gold, self.vip = self.guild.role("Gold"), self.guild.role("VIP")
        self.general = self.guild.channel("general")
        self.robin = Member(self.guild, "Robin", joined_days=90)
        self.kim = Member(self.guild, "Kim", joined_days=90)
        self.admin = Member(self.guild, "Sam", manage_guild=True, joined_days=90,
                            roles=[self.guild.role("Boss", position=8)])
        self.guild.members = [self.guild.me, self.robin, self.kim, self.admin]

    plugin = property(lambda self: self.registry.loaded["economy"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    wallets = property(lambda self: self.plugin.wallets)

    async def load(self):
        assert await self.registry.load("economy"), self.registry.errors
        self.service._task.cancel()  # Time only passes when a test says so.

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, getattr(value, "id", value))

    async def has(self, member):
        return await self.wallets.balance(member)

    async def say(self, member, channel=None):
        message = SimpleNamespace(
            author=member, channel=channel or self.general, guild=self.guild, webhook_id=None,
            type=discord.MessageType.default,
        )
        for listener in self.bot.extra_events["on_message"]:
            await listener(message)

    async def call(self, method, path, body=None, status=200):
        options = {} if body is None else {"json": body}
        async with self._http.request(method, f"/economy{path}", **options) as response:
            answer = await response.json()
            assert response.status == status, answer
            return answer

    async def command(self, name, user, /, **arguments):
        cog = self.bot.get_cog("EconomyCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = Interaction(user, self.general)
        try:
            for check in command.checks:
                if "cooldown" not in check.__qualname__:
                    await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction

    async def press(self, view, item, user):
        interaction = Interaction(user, self.general)
        if await view.interaction_check(interaction):
            try:
                await item.callback(interaction)
            except Exception as error:
                await view.on_error(interaction, error, item)
        return interaction

    async def sell(self, role=None, price=100, **options):
        await self.service.shop.put(role or self.gold, price, **options)

    async def buy(self, member, role=None, price=100, days=0):
        return await self.service.shop.buy(member, (role or self.gold).id, price, days)

    async def later(self, days):
        """Let time pass for purchases and daily rewards."""
        by = int(days * DAY)
        await self.store.db.execute("UPDATE daily SET claimed_at = claimed_at - ?", (by,))
        for column in ("bought_at", "given_at", "expires_at"):
            await self.store.db.execute(
                f"UPDATE purchases SET {column} = {column} - ? WHERE {column} > 0", (by,)
            )


@pytest.fixture(params=["doppler", "own"])
async def eco(doppler, http, request):
    """With Doppler's wallets, and with our own."""
    if request.param == "own":
        request.getfixturevalue("without_coins")
    harness = Harness(doppler, http)
    doppler.install(ROOT / "economy")
    await harness.load()
    return harness


# ------------------------------------------------------------------ earning


async def test_messages_earn_coins_once_per_minute(eco):
    await eco.set(chat_min=5, chat_max=5)
    await eco.say(eco.robin)
    await eco.say(eco.robin)
    assert await eco.has(eco.robin) == 5
    eco.service._chatted[eco.robin.id] -= 61
    await eco.say(eco.robin)
    assert await eco.has(eco.robin) == 10
    await eco.say(eco.guild.me)
    assert [row["user_id"] for row in await eco.wallets.top()] == [eco.robin.id]


async def test_settings_out_of_range_are_brought_back(eco):
    await eco.set(chat_min=20, chat_max=-5, chat_wait=-1, daily_coins=-7, streak_days=0)
    config = await eco.service.config()
    assert (config.chat_min, config.chat_max, config.chat_wait) == (20, 20, 10)
    assert (config.daily_coins, config.streak_days) == (0, 1)
    await eco.say(eco.robin)
    assert await eco.has(eco.robin) == 20


async def test_places_and_roles_without_coins(eco):
    category = eco.guild.category("Staff")
    eco.general.category, eco.general.category_id = category, category.id
    await eco.call("POST", "/excluded", {"kind": "channel", "id": str(category.id)})
    await eco.say(eco.robin)
    assert await eco.has(eco.robin) == 0
    other = eco.guild.channel("other")
    eco.kim.roles.append(eco.vip)
    data = await eco.call("POST", "/excluded", {"kind": "role", "id": str(eco.vip.id)})
    assert {row["name"] for row in data["excluded"]} == {"Staff", "VIP"}
    await eco.say(eco.kim, other)
    await eco.say(eco.robin, other)
    assert await eco.has(eco.kim) == 0 < await eco.has(eco.robin)
    await eco.call("POST", "/excluded/delete", {"id": str(eco.vip.id)})
    await eco.say(eco.kim, other)
    assert await eco.has(eco.kim) > 0
    await eco.call("POST", "/excluded", {"kind": "role", "id": str(eco.guild.everyone.id)}, 404)
    await eco.call("POST", "/excluded", {"kind": "user", "id": "1"}, 400)


async def test_voice(eco):
    channel = SimpleNamespace(id=fakes.next_id(), members=[])
    eco.guild.voice_channels = [channel]
    for member in (eco.robin, eco.kim, eco.admin):
        member.voice = SimpleNamespace(self_deaf=False, deaf=False)
    eco.admin.voice.self_deaf = True

    async def talk(*people, minutes=10):
        channel.members = list(people)
        for _ in range(minutes):
            eco.service._ticked -= 60
            await eco.service.tick()

    await talk(eco.robin, eco.admin, eco.guild.me)
    assert await eco.has(eco.robin) == 0  # The others are deafened or a bot.
    await talk(eco.robin, eco.kim, eco.admin, minutes=9)
    assert await eco.has(eco.robin) == 0
    await talk(eco.robin, eco.kim, eco.admin, minutes=1)
    assert [await eco.has(one) for one in (eco.robin, eco.kim, eco.admin)] == [10, 10, 0]
    eco.guild.afk_channel = channel
    await talk(eco.robin, eco.kim)
    assert await eco.has(eco.robin) == 10
    eco.guild.afk_channel = None
    eco.service._ticked -= 10 * DAY  # A long pause is not time spent talking.
    await eco.service.tick()
    assert await eco.has(eco.robin) == 10


async def test_daily_reward_and_streak(eco):
    got = [(await eco.service.claim_daily(eco.robin))["amount"]]
    again = await eco.command("daily", eco.robin)
    assert "already had" in again.last
    for _ in range(8):
        await eco.later(1)
        got.append((await eco.service.claim_daily(eco.robin))["amount"])
    assert got == [100, 110, 120, 130, 140, 150, 160, 160, 160]
    await eco.later(2)
    assert "1 day in a row" in (await eco.command("daily", eco.robin)).last
    assert await eco.has(eco.robin) == sum(got) + 100
    await eco.set(daily_coins=0)
    assert "no daily reward" in (await eco.command("daily", eco.kim)).last


async def test_daily_reward_only_once_at_the_same_time(eco):
    answers = await asyncio.gather(*(eco.command("daily", eco.robin) for _ in range(5)))
    assert sum("You got" in answer.last for answer in answers) == 1
    assert await eco.has(eco.robin) == 100


async def test_daily_reward_is_not_lost_when_it_fails(eco, monkeypatch):
    async def broken(*_):
        raise RuntimeError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(type(eco.wallets), "add", broken)
        assert "went wrong" in (await eco.command("daily", eco.robin)).last
    assert "You got" in (await eco.command("daily", eco.robin)).last


# ------------------------------------------------------------------- paying


async def test_paying(eco):
    await eco.wallets.add(eco.robin, 100)
    paid = await eco.command("pay", eco.robin, member=eco.kim, amount=30)
    assert "paid" in paid.last and paid.options["allowed_mentions"].users == [eco.kim]
    assert paid.options["ephemeral"] is False
    assert (await eco.has(eco.robin), await eco.has(eco.kim)) == (70, 30)
    for member, amount, words in ((eco.kim, 71, "only have"), (eco.robin, 1, "yourself"), (eco.guild.me, 1, "Bots")):
        refused = await eco.command("pay", eco.robin, member=member, amount=amount)
        assert words in refused.last and refused.options["ephemeral"]
    await eco.set(allow_pay=False)
    assert "cannot pay" in (await eco.command("pay", eco.robin, member=eco.kim, amount=1)).last
    assert await eco.has(eco.robin) == 70


async def test_name_and_emoji_of_the_coins(eco):
    own = not hasattr(eco.plugin.ctx, "economy")
    assert ("currency_name" in {field["key"] for field in (await eco.call("GET", "/settings"))["fields"]}) is own
    if own:
        await eco.call("PUT", "/settings", {"values": {"currency_symbol": "<:gem:123>", "currency_name": "gems"}})
    else:
        await database.set_settings("currency_symbol", "<:gem:123>", category="Main")
        await database.set_settings("currency_name", "gems", category="Main")
    await eco.wallets.add(eco.robin, 1234)
    shown = (await eco.command("balance", eco.kim, member=eco.robin)).embed
    assert shown.fields[0].value == "<:gem:123> **1,234** gems" and len(shown.fields) == 1
    # The page cannot draw the server's emoji.
    assert (await eco.call("GET", "/overview"))["currency"] == {"name": "gems", "symbol": "", "own": own}
    assert Currency("", "coins").text(1) == "**1** coin" and Currency("🪙", "red gems").text(2) == "🪙 **2** red gems"


# --------------------------------------------------------------------- shop


async def test_buying_with_the_menu(eco):
    await eco.sell(price=100, description="Shiny")
    await eco.sell(eco.vip, price=5000, days=7)
    await eco.wallets.add(eco.robin, 150)
    shop = await eco.command("shop", eco.robin)
    assert "Shiny" in shop.embed.description and "for 7 days" in shop.embed.description
    view = shop.view
    assert [option.label for option in view.choose.options] == ["@Gold", "@VIP"]
    assert "yourself" in (await eco.press(view, view.choose, eco.kim)).last

    view.choose._values = [f"role:{eco.gold.id}"]
    assert "costs **100** coins" in (await eco.press(view, view.choose, eco.robin)).embed.description
    await eco.press(view, view.back, eco.robin)
    assert view.children == [view.choose]
    await eco.press(view, view.choose, eco.robin)
    first, second = await asyncio.gather(*(eco.press(view, view.confirm, eco.robin) for _ in range(2)))
    assert "You now have" in first.last and "**50** coins left" in first.last and second.last is None
    assert eco.gold in eco.robin.roles and await eco.has(eco.robin) == 50
    assert view not in eco.service.views

    shop = await eco.command("shop", eco.robin)
    assert "yours" in shop.embed.description and [o.label for o in shop.view.choose.options] == ["@VIP"]
    shop.view.choose._values = [f"role:{eco.vip.id}"]
    await eco.press(shop.view, shop.view.choose, eco.robin)
    refused = await eco.press(shop.view, shop.view.confirm, eco.robin)
    assert "You need **4,950** coins more in your wallet" in refused.last
    assert await eco.has(eco.robin) == 50 and len(await eco.store.purchases()) == 1


async def test_buying_the_same_role_at_once_costs_once(eco):
    await eco.sell()
    await eco.wallets.add(eco.robin, 1000)
    results = await asyncio.gather(*(eco.buy(eco.robin) for _ in range(5)), return_exceptions=True)
    assert sum(isinstance(result, dict) for result in results) == 1
    assert await eco.has(eco.robin) == 900


async def test_places(eco):
    await eco.sell(places=1)
    for member in (eco.robin, eco.kim):
        await eco.wallets.add(member, 100)
    results = await asyncio.gather(eco.buy(eco.robin), eco.buy(eco.kim), return_exceptions=True)
    assert [getattr(result, "message", None) for result in results].count("This role is sold out.") == 1
    assert await eco.has(eco.robin) + await eco.has(eco.kim) == 100
    assert "sold out" in (await eco.command("shop", eco.admin)).embed.description
    row = (await eco.call("GET", "/purchases"))["purchases"][0]
    await eco.call("POST", "/purchases/end", {"id": row["id"], "refund": False})
    assert "1 left" in (await eco.command("shop", eco.admin)).embed.description


async def test_an_offer_that_changed_is_not_bought(eco):
    await eco.sell(price=100)
    await eco.wallets.add(eco.robin, 1000)
    await eco.sell(price=900)
    for changes in ({}, {"price": 900, "days": 7}):
        with pytest.raises(Exception, match="just changed"):
            await eco.buy(eco.robin, **changes)
    await eco.service.shop.remove(eco.gold.id)
    with pytest.raises(Exception, match="no longer for sale"):
        await eco.buy(eco.robin, price=900)
    assert await eco.has(eco.robin) == 1000


async def test_coins_come_back_when_discord_refuses(eco):
    await eco.sell(places=1)
    await eco.wallets.add(eco.robin, 100)
    for error in (fakes.forbidden(), OSError("offline")):
        eco.robin.role_error = error
        with pytest.raises(Exception, match="got your coins back"):
            await eco.buy(eco.robin)
        assert await eco.has(eco.robin) == 100 and await eco.store.purchases() == []
    entries = (await eco.call("GET", "/history"))["entries"]
    assert [(entry["kind"], entry["amount"]) for entry in entries[:2]] == [("refund", 100), ("buy", -100)]
    eco.robin.role_error = None
    await eco.buy(eco.robin)


async def test_roles_that_cannot_be_sold(eco):
    staff = eco.guild.role("Mod", permissions=discord.Permissions(kick_members=True).value)
    managed = eco.guild.role("Booster")
    managed.managed = True
    await eco.set(who="role", need_role_id=eco.vip)
    for role, words in ((staff, "Kick Members"), (managed, "managed"), (eco.guild.everyone, "everybody"),
                        (eco.vip, "need it to take part")):
        body = {"id": str(role.id), "price": 5, "days": 0, "places": 0}
        assert words in (await eco.call("POST", "/shop", body, 400))["message"]
    # A role that gets staff permissions later can no longer be bought.
    await eco.set(who="everyone")
    await eco.sell()
    await eco.wallets.add(eco.robin, 100)
    eco.gold._permissions = discord.Permissions(ban_members=True).value
    assert "nothing for sale" in (await eco.command("shop", eco.robin)).embed.description
    with pytest.raises(Exception, match="no longer for sale"):
        await eco.buy(eco.robin)
    assert "Ban Members" in (await eco.call("GET", "/overview"))["problems"][0]


async def test_bought_for_some_days(eco):
    await eco.sell(days=7)
    await eco.wallets.add(eco.robin, 300)
    await eco.buy(eco.robin, days=7)
    await eco.later(6)
    await eco.service.tick()
    assert eco.gold in eco.robin.roles
    await eco.later(1)
    eco.robin.role_error = fakes.forbidden()
    await eco.service.tick()
    assert "did not take @Gold away" in (await eco.call("GET", "/overview"))["problems"][0]
    eco.robin.role_error = None
    await eco.service.tick()
    assert eco.gold not in eco.robin.roles and await eco.store.purchases() == []
    assert (await eco.call("GET", "/overview"))["problems"] == []
    await eco.buy(eco.robin, days=7)
    assert eco.gold in eco.robin.roles


async def test_coming_back_and_roles_taken_by_staff(eco):
    await eco.sell()
    await eco.wallets.add(eco.robin, 200)
    await eco.buy(eco.robin)
    await eco.later(1)
    eco.robin.roles.clear()
    await eco.service.tick()
    assert eco.robin.roles == []  # Staff took it away, so it stays away,
    eco.guild.members.remove(eco.robin)
    await eco.service.tick()
    eco.robin.joined_at = discord.utils.utcnow() + timedelta(seconds=2)
    eco.guild.members.append(eco.robin)
    await eco.service.tick()
    assert eco.robin.roles == [eco.gold]  # but a rejoin brings it back.
    eco.robin.roles.clear()
    await eco.buy(eco.robin)
    assert len(await eco.store.purchases()) == 1


async def test_purchases_that_a_crash_interrupted(eco):
    await eco.sell()
    now = int(time.time())
    await eco.store.reserve(eco.robin.id, eco.gold.id, 100, now, 0)
    paid = await eco.store.reserve(eco.kim.id, eco.gold.id, 100, now, 0)
    refused = await eco.store.reserve(eco.admin.id, eco.vip.id, 70, now, 0)
    for purchase in (paid, refused):
        await eco.store.note_paid(purchase)
    eco.vip.position = 20
    assert await eco.registry.reload("economy")
    eco.service._task.cancel()
    await eco.service.tick()
    assert eco.gold in eco.kim.roles and eco.gold not in eco.robin.roles
    assert await eco.has(eco.admin) == 70
    assert [row["id"] for row in await eco.store.purchases()] == [paid]
    kinds = [entry["kind"] for entry in (await eco.call("GET", "/history?show=shop"))["entries"]]
    assert kinds == ["refund", "interrupted"]


async def test_staff_end_purchases(eco):
    await eco.sell(price=80)
    await eco.wallets.add(eco.robin, 80)
    await eco.buy(eco.robin, price=80)
    (row,) = (await eco.call("GET", "/purchases?q=rob"))["purchases"]
    assert row["member"]["name"] == "Robin" and not row["missing"]
    assert (await eco.call("GET", "/purchases?q=kim"))["total"] == 0
    await eco.call("POST", "/purchases/end", {"id": row["id"]}, 400)
    eco.gold.position = 20
    refused = await eco.call("POST", "/purchases/end", {"id": row["id"], "refund": True}, 400)
    assert "above @Gold" in refused["message"]
    eco.gold.position = 1
    await eco.call("POST", "/purchases/end", {"id": row["id"], "refund": True})
    assert eco.gold not in eco.robin.roles and await eco.has(eco.robin) == 80
    await eco.call("POST", "/purchases/end", {"id": row["id"], "refund": True}, 404)
    assert await eco.has(eco.robin) == 80


# ---------------------------------------------------------------- who takes part


async def test_only_members_with_a_role(eco):
    await eco.set(who="role")
    await eco.sell()
    await eco.wallets.add(eco.robin, 100)
    await eco.say(eco.robin)
    assert await eco.has(eco.robin) == 100
    assert "not set up yet" in (await eco.command("daily", eco.robin)).last
    assert "Choose the role" in (await eco.command("economy-admin status", eco.admin)).last
    await eco.set(need_role_id=eco.vip)
    for name, arguments in (("daily", {}), ("shop", {}), ("pay", {"member": eco.kim, "amount": 1})):
        assert eco.vip.mention in (await eco.command(name, eco.robin, **arguments)).last
    with pytest.raises(Exception, match="take part"):
        await eco.buy(eco.robin)
    eco.robin.roles.append(eco.vip)
    await eco.buy(eco.robin)


async def test_the_shop_waits_for_verifier(eco):
    await eco.sell()
    await eco.wallets.add(eco.robin, 200)
    await eco.buy(eco.robin)
    eco.registry.manifests["verifier"] = SimpleNamespace(id="verifier")
    eco.robin.roles.clear()
    eco.robin.joined_at = discord.utils.utcnow() + timedelta(seconds=2)
    await eco.service.tick()
    assert eco.robin.roles == []
    assert "not open yet" in (await eco.command("shop", eco.robin)).last
    with pytest.raises(Exception, match="not open yet"):
        await eco.buy(eco.robin)
    assert "Verifier" in (await eco.call("GET", "/overview"))["problems"][0]
    await eco.set(who="always")
    await eco.service.tick()
    assert eco.robin.roles == [eco.gold]
    del eco.registry.manifests["verifier"]


# -------------------------------------------------------------------- staff


async def test_staff_commands(eco):
    for name, arguments in (("give", {"member": eco.robin, "amount": 5}), ("sell", {"role": eco.gold, "price": 5}),
                            ("status", {})):
        refused = await eco.command(f"economy-admin {name}", eco.robin, **arguments)
        assert "Manage Server" in refused.last
    assert "**50** coins" in (await eco.command("economy-admin give", eco.admin, member=eco.robin, amount=50)).last
    assert "only have" in (await eco.command("economy-admin take", eco.admin, member=eco.robin, amount=51)).last
    assert "**20** coins" in (await eco.command("economy-admin take", eco.admin, member=eco.robin, amount=30)).last
    await eco.command("economy-admin set", eco.admin, member=eco.robin, amount=7)
    assert "Bots" in (await eco.command("economy-admin give", eco.admin, member=eco.guild.me, amount=1)).last
    entries = (await eco.call("GET", f"/history?show=staff&member={eco.robin.id}"))["entries"]
    assert [(entry["text"], entry["amount"]) for entry in entries] == [
        ("Sam set the coins of Robin", -13), ("Sam took coins from Robin", -30), ("Sam gave coins to Robin", 50)]

    high = eco.guild.role("Above", position=9)
    assert "below your own" in (await eco.command("economy-admin sell", eco.admin, role=high, price=5)).last
    sold = await eco.command("economy-admin sell", eco.admin, role=eco.gold, price=5, days=1)
    assert "for 1 day" in sold.last and "⚠️" not in sold.last
    assert "no longer" in (await eco.command("economy-admin unsell", eco.admin, role=eco.gold)).last
    assert "not in the shop" in (await eco.command("economy-admin unsell", eco.admin, role=eco.gold)).last


async def test_richest(eco):
    people = [Member(eco.guild, f"M{number}") for number in range(12)]
    eco.guild.members += people
    for number, member in enumerate(people, start=1):
        await eco.wallets.add(member, number)
    gone = Member(eco.guild, "Gone")
    await eco.wallets.add(gone, 999)
    board = await eco.command("richest", eco.robin)
    assert "🥇 M11" in board.embed.description and "Gone" not in board.embed.description
    turned = await eco.press(board.view, board.view.next, eco.robin)
    assert "#12" in turned.embed.description and "**1** coin" in turned.embed.description
    board.view.stop()
    assert "Place #1 " in (await eco.command("balance", eco.robin, member=people[-1])).embed.description
    assert not (await eco.command("balance", eco.robin)).embed.description


async def test_members_on_the_page(eco):
    await eco.wallets.add(eco.robin, 40)
    data = await eco.call("GET", "/members")
    assert data["total"] == 1 and data["coins"] == 40 and data["members"][0]["id"] == str(eco.robin.id)
    (kim,) = (await eco.call("GET", "/members?q=KI"))["members"]
    assert kim["rank"] is None and kim["total"] == 0
    assert (await eco.call("POST", "/coins", {"id": kim["id"], "action": "give", "amount": 5})) == {"balance": 5}
    for bad in ({"action": "give", "amount": 0}, {"action": "give", "amount": True},
                {"action": "give", "amount": 2**40}, {"action": "steal", "amount": 1},
                {"action": [], "amount": 1}, {"id": 5, "action": "set", "amount": 1}):
        await eco.call("POST", "/coins", {"id": kim["id"], **bad}, 400)
    await eco.call("POST", "/coins", {"id": "5", "action": "set", "amount": 1}, 404)
    await eco.call("POST", "/reset", {}, 400)
    await eco.call("POST", "/reset", {"confirm": True})
    assert await eco.wallets.top() == []
    entry = (await eco.call("GET", "/history"))["entries"][0]
    assert entry["text"] == "The dashboard emptied all wallets"
    for path in ("/members?page=0", "/members?page=x", f"/members?q={'a' * 101}", "/history?show=x",
                 "/history?member=x"):
        await eco.call("GET", path, status=400)


async def test_shop_on_the_page(eco):
    data = await eco.call("GET", "/shop")
    assert {role["name"] for role in data["roles"]} == {"Gold", "VIP", "Boss", "Doppler"}
    body = {"id": str(eco.gold.id), "price": 5, "days": 0, "places": 0, "description": " a \n b "}
    (item,) = (await eco.call("POST", "/shop", body))["items"]
    assert item["description"] == "a b" and item["role_id"] == str(eco.gold.id)
    for change in ({"price": 0}, {"price": 1.5}, {"days": -1}, {"days": 366}, {"places": "1"}, {"description": 3},
                   {"description": "x" * 81}, {"description": "\ud800"}, {"id": "0"}, {"id": int(body["id"])}):
        await eco.call("POST", "/shop", {**body, **change}, 400)
    await eco.call("POST", "/shop", {**body, "id": "77"}, 404)
    assert (await eco.call("POST", "/shop", {**body, "price": 6}))["items"][0]["price"] == 6
    assert (await eco.call("POST", "/shop/delete", {"id": body["id"]}))["items"] == []
    for number in range(25):
        await eco.sell(eco.guild.role(f"R{number}"), description="d" * 80)
    assert "up to 25" in (await eco.call("POST", "/shop", body, 400))["message"]
    shop = await eco.command("shop", eco.robin)
    assert len(shop.view.choose.options) == 10 and shop.view.pages == 3
    await eco.press(shop.view, shop.view.next, eco.robin)
    last = await eco.press(shop.view, shop.view.next, eco.robin)
    assert len(shop.view.choose.options) == 5 and shop.view.next.disabled and "R24" not in last.embed.title


async def test_old_history_is_deleted(eco):
    await eco.store.record("staff", 1, 1)
    await eco.store.record("staff", 2, 1)
    await eco.store.db.execute("UPDATE history SET at = at - ? WHERE user_id = 1", (91 * DAY,))
    await eco.service.tick()
    assert (await eco.call("GET", "/history"))["total"] == 1


# ------------------------------------------------------------------ plumbing


async def test_settings_on_the_page(eco):
    fields = {field["key"]: field for field in (await eco.call("GET", "/settings"))["fields"]}
    assert fields["chat_min"]["min"] == 0 and len(fields) == (24 if hasattr(eco.plugin.ctx, "economy") else 26)
    await eco.call("PUT", "/settings", {"values": {"daily_coins": 5}})
    await eco.call("PUT", "/settings", {"values": {"daily_coins": -5}}, 400)
    assert (await eco.service.claim_daily(eco.robin))["amount"] == 5


async def test_not_connected_yet(eco):
    await eco.sell()
    eco.bot.online.clear()
    assert (await eco.call("GET", "/overview"))["connected"] is False
    assert (await eco.call("GET", "/shop"))["roles"] == []
    await eco.call("GET", "/members", status=503)
    await eco.service.tick()


async def test_reload_waits_for_a_purchase(eco):
    await eco.sell()
    await eco.wallets.add(eco.robin, 100)
    service, go = eco.service, asyncio.Event()

    async def slow(role, *, reason):
        await go.wait()
        eco.robin.roles.append(role)

    async def until(check):
        for _ in range(1000):
            if check():
                return
            await asyncio.sleep(0.001)
        raise AssertionError("It never happened.")

    started = []
    eco.robin.add_roles = lambda *args, **options: started.append(1) or slow(*args, **options)
    buying = asyncio.create_task(eco.buy(eco.robin))
    await until(lambda: started)
    reloading = asyncio.create_task(eco.registry.reload("economy"))
    await until(lambda: service.stopping)
    with pytest.raises(Exception, match="restarting"):
        await service.claim_daily(eco.robin)
    go.set()
    assert await reloading and (await buying)["balance"] == 0
    eco.service._task.cancel()
    assert (await eco.store.purchases())[0]["given_at"] and list(eco.service.shop.items) == [eco.gold.id]


async def test_untrusted_source(doppler, http):
    eco = Harness(doppler, http)
    doppler.install(ROOT / "economy")
    doppler.set_trusted(False)
    await eco.load()
    (entry,) = await doppler.registry.describe()
    assert len(entry["settings_schema"]) == (24 if hasattr(api, "EconomyAccess") else 26)
    assert "You got" in (await eco.command("daily", eco.robin)).last


async def test_newer_database_is_left_alone(eco):
    await eco.store.db.execute("PRAGMA user_version = 99")
    assert not await eco.registry.reload("economy")
    assert "newer version" in eco.registry.errors["economy"]


async def test_sample_answers_match_the_endpoints(eco):
    await eco.sell(description="x")
    await eco.wallets.add(eco.robin, 500)
    await eco.buy(eco.robin)
    await eco.service.claim_daily(eco.robin)
    samples = json.loads(FIXTURE.read_text(encoding="utf-8"))["endpoints"]
    ring = {"name": "Ring", "price": 5, "need_role_id": "0", "effects": [{"kind": "request", "chance": 100}],
            "sell_price": 0, "stock": -1, "most": 0, "use_wait": 0, "listed": True, "instant": False,
            "tradable": True, "reusable": False}
    item_id = await eco.service.items.put(ring)
    await eco.service.items.hand_out(eco.robin, item_id, 2)
    await eco.service.items.use(eco.robin, item_id)
    await eco.service.income.set_income(eco.gold.id, 5, 24)
    await eco.service.income.set_boost(eco.gold.id, 150)
    for path in ("/overview", "/members", "/shop", "/items", "/requests", "/earning", "/statistics", "/inventory",
                 "/purchases", "/history", "/excluded", "/settings"):
        query = f"?id={eco.robin.id}" if path == "/inventory" else ""
        answer, sample = await eco.call("GET", path + query), samples[f"GET {path}"]
        assert set(answer) == set(sample), path
        for key, value in answer.items():
            if path == "/settings" and key == "fields":
                value = [field for field in value if field["type"] == "int"]
            if isinstance(value, list) and value and isinstance(value[0], dict):
                assert set(value[0]) == set(sample[key][0]), (path, key)
    assert [field["key"] for field in samples["GET /settings"]["fields"]] == [
        key for key in eco.plugin.settings._schema if key not in ("auto_setup", "currency_name", "currency_symbol")]
