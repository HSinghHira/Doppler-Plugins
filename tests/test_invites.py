import asyncio
import json
import sys
import time
from datetime import timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

from invites import links, messages

FIXTURE = ROOT / "tests" / "fixtures" / "invites.json"
DAY = 86400


class Member(fakes.Member):
    def __init__(self, guild, name, rejoined=False, **options):
        super().__init__(guild, name, **options)
        self.name = name.lower()
        self.flags = SimpleNamespace(did_rejoin=rejoined)
        self.taken = []

    async def remove_roles(self, role, *, reason):
        self.roles.remove(role)
        self.taken.append(role)


def invite(code, inviter, uses=0, max_uses=0):
    return SimpleNamespace(code=code, inviter=inviter, uses=uses, max_uses=max_uses, expires_at=None)


class Harness:
    """Drives Invite Tracker through joins, commands and endpoints. Time only passes with later()."""

    def __init__(self, doppler, http):
        self.doppler, self._http = doppler, http
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self.guild.name, self.guild.features, self.guild.me.bot = "The Den", [], True
        self.guild.me.roles = [self.guild.role("Doppler", position=9)]
        self.guild.me.guild_permissions = discord.Permissions(manage_roles=True, manage_guild=True)
        self.bronze, self.gold = self.guild.role("Bronze"), self.guild.role("Gold")
        self.news, self.staff_log = self.guild.channel("news"), self.guild.channel("staff")
        self.robin = Member(self.guild, "Robin", joined_days=90)
        self.kim = Member(self.guild, "Kim", joined_days=90)
        self.admin = Member(self.guild, "Sam", manage_guild=True, joined_days=90,
                            roles=[self.guild.role("Boss", position=8)])
        self.guild.members = [self.guild.me, self.robin, self.kim, self.admin]
        self.by_robin, self.by_kim = invite("robin1", self.robin, 3), invite("kim1", self.kim, 1)
        self.invites, self.invite_error, self.vanity = [self.by_robin, self.by_kim], None, None

        async def fetch():
            if self.invite_error:
                raise self.invite_error
            return [SimpleNamespace(**vars(one)) for one in self.invites]

        async def vanity():
            return self.vanity

        self.guild.invites, self.guild.vanity_invite = fetch, vanity

    plugin = property(lambda self: self.registry.loaded["invites"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    async def load(self):
        assert await self.registry.load("invites"), self.registry.errors
        for task in self.service._tasks:
            task.cancel()
        sys.modules[type(self.service).__module__].RETRY_AFTER = 0
        await self.look()

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, getattr(value, "id", value))

    async def look(self):
        await self.service.track()
        await self.service.reward()

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events.get(f"on_{name}", []):
            await listener(*arguments)

    async def arrive(self, name, link=None, look=True, **options):
        member = Member(self.guild, name, **options)
        await self.enter(member, link, look)
        return member

    async def enter(self, member, link=None, look=True):
        if link:
            link.uses += 1
            if link.max_uses and link.uses >= link.max_uses:
                self.invites.remove(link)
        self.guild.members.append(member)
        await self.event("member_join", member)
        if look:
            await self.look()

    async def come_back(self, member, link=None):
        member.joined_at, member.roles = discord.utils.utcnow(), []
        await self.enter(member, link)

    async def leave(self, member, look=True):
        self.guild.members.remove(member)
        await self.event("member_remove", member)
        if look:
            await self.look()

    async def later(self, days, look=True):
        for member in self.guild.members:
            member.joined_at -= timedelta(days=days)
        for column in ("joined_at", "left_at", "counted_at"):
            await self.store.db.execute(f"UPDATE joins SET {column} = {column} - ?", (days * DAY,))
        self.service._installed_at -= days * DAY
        if look:
            await self.look()

    async def status(self, member):
        config = await self.service.config()
        return (await self.service._row(config, member.id))["status"]

    async def inviter(self, member):
        return (await self.service._row(await self.service.config(), member.id))["inviter_id"]

    async def total(self, member):
        return (await self.service.standing(member))["invites"]

    async def call(self, method, path, body=None, status=200):
        options = {} if body is None else {"json": body}
        async with self._http.request(method, f"/invites{path}", **options) as response:
            answer = await response.json()
            assert response.status == status, answer
            return answer

    async def command(self, name, user, **arguments):
        cog = self.bot.get_cog("InvitesCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = Interaction(user, self.news)
        try:
            for check in command.checks:
                if "cooldown" not in check.__qualname__:
                    await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction


class Interaction(fakes.Interaction):
    embed = None

    async def _send(self, content=None, *, embed=None, **options):
        self.embed = embed
        await super()._send(content, **options)


@pytest.fixture
async def invites(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "invites")
    await harness.load()
    return harness


# ---------------------------------------------------------------- the links


def known(*items):
    found = links.Links()
    found.known = {link.code: link for link in items}
    return found


def test_links_that_disappear():
    now, single = time.time(), links.Link("once", 7, uses=0, max_uses=1)
    assert known(single).credit({}, 1, now, True) == links.Credit(7, "once")
    for wrong in (links.Link("once", 7, 0, 0), links.Link("once", 7, 0, 3),
                  links.Link("once", 7, 0, 1, expires_at=int(now) - 5)):
        assert known(wrong).credit({}, 1, now, True) == links.Credit()
    for ago, found in ((5, links.Credit(7, "once")), (60, links.Credit())):
        tracker = known(single)
        tracker.deleted("once", now - ago)
        assert tracker.credit({}, 1, now, True) == found


def test_unexplained_uses_wait_for_their_join():
    before, after = links.Link("a", 7, 1), {"a": links.Link("a", 7, 3)}
    tracker = known(before)
    assert tracker.credit(after, 1, 100, True).inviter_id == 7
    assert tracker.credit(after, 1, 105, True).inviter_id == 7
    assert tracker.credit(after, 1, 110, True).inviter_id is None
    tracker = known(before)
    tracker.credit(after, 1, 100, True)
    assert tracker.credit(after, 1, 100 + links.LATE + 1, True).inviter_id is None


def test_messages(invites):
    assert messages.span(3 * DAY + 5) == "3 days" and messages.span(3600) == "1 hour" and "less" in messages.span(3)
    invites.robin.display_name = "{role} @everyone"
    sent = messages.reward_message("{member} {name} {role} {invites}", invites.robin, invites.gold, 1234)
    assert sent["content"] == f"{invites.robin.mention} {{role}} @\u200beveryone Gold 1,234"
    assert sent["allowed_mentions"].users == [invites.robin] and not sent["allowed_mentions"].everyone


# -------------------------------------------------------------- who invited


async def test_finds_the_inviter(invites):
    ada = await invites.arrive("Ada", invites.by_robin)
    ben = await invites.arrive("Ben", invites.by_kim)
    cleo = await invites.arrive("Cleo")
    assert await invites.inviter(ada) == invites.robin.id
    assert await invites.inviter(ben) == invites.kim.id
    assert await invites.inviter(cleo) is None


async def test_new_and_single_use_links(invites):
    fresh = invite("new", invites.kim)
    invites.invites.append(fresh)
    assert await invites.inviter(await invites.arrive("Ada", fresh)) == invites.kim.id
    once = invite("once", invites.robin, max_uses=1)
    invites.invites.append(once)
    await invites.event("invite_create", once)
    member = Member(invites.guild, "Ben")
    await invites.event("invite_delete", once)  # Discord sends this first.
    await invites.enter(member, once)
    assert await invites.inviter(member) == invites.robin.id


async def test_joining_together(invites):
    same = [await invites.arrive(name, invites.by_robin, look=False) for name in ("A", "B", "C")]
    await invites.look()
    assert {await invites.inviter(member) for member in same} == {invites.robin.id}
    # With links of two people, nobody can tell who used which.
    mixed = [await invites.arrive("D", invites.by_robin, look=False),
             await invites.arrive("E", invites.by_kim, look=False)]
    await invites.look()
    assert {await invites.inviter(member) for member in mixed} == {None}
    assert await invites.inviter(await invites.arrive("F", invites.by_kim)) == invites.kim.id


async def test_own_address_bots_and_oneself(invites):
    invites.guild.features = ["VANITY_URL"]
    invites.vanity = invite("den", None, 10)
    await invites.event("ready")
    await invites.look()
    member = await invites.arrive("Ada", invites.vanity)
    row = await invites.service._row(await invites.service.config(), member.id)
    assert (row["inviter_id"], row["code"]) == (None, "den")

    by_bot = invite("bot", invites.guild.me)
    invites.invites.append(by_bot)
    assert await invites.inviter(await invites.arrive("Ben", by_bot)) is None

    await invites.leave(invites.kim)
    await invites.come_back(invites.kim, invites.by_kim)
    assert await invites.inviter(invites.kim) is None

    robot = Member(invites.guild, "Robot")
    robot.bot = True
    await invites.enter(robot)
    assert robot.id not in await invites.store.times()


async def test_joins_and_leaves_while_away(invites):
    gone = await invites.arrive("Ada", invites.by_robin)
    await invites.registry.unload("invites")
    invites.guild.members.remove(gone)
    missed = Member(invites.guild, "Ben")
    invites.guild.members.append(missed)
    invites.by_kim.uses += 1
    await invites.load()
    assert await invites.inviter(missed) == invites.kim.id
    assert await invites.status(gone) == "left"
    assert await invites.inviter(await invites.arrive("Cleo")) is None


async def test_uses_from_while_away_are_not_credited_later(invites):
    await invites.registry.unload("invites")
    invites.by_robin.uses += 4  # They came and left.
    await invites.load()
    assert await invites.inviter(await invites.arrive("Ada")) is None


async def test_without_permission_and_when_discord_fails(invites):
    invites.guild.me.guild_permissions.update(manage_guild=False)
    assert await invites.inviter(await invites.arrive("Ada", invites.by_robin)) is None
    assert "Manage Server" in (await invites.call("GET", "/overview"))["problems"][0]
    invites.guild.me.guild_permissions.update(manage_guild=True)
    await invites.look()
    assert await invites.inviter(await invites.arrive("Ben", invites.by_robin)) == invites.robin.id

    invites.invite_error = fakes.http_error(discord.HTTPException, 503)
    member = await invites.arrive("Cleo", invites.by_kim, look=False)
    with pytest.raises(Exception, match="503"):
        await invites.service.track()
    assert member.id not in await invites.store.times()
    invites.invite_error = None
    await invites.look()
    assert await invites.inviter(member) == invites.kim.id


# ----------------------------------------------------------- what it counts


async def test_counts_after_the_stay(invites):
    member = await invites.arrive("Ada", invites.by_robin)
    await invites.later(6)
    assert await invites.status(member) == "waiting" and await invites.total(invites.robin) == 0
    await invites.later(1)
    assert await invites.status(member) == "counted" and await invites.total(invites.robin) == 1
    await invites.leave(member)
    assert await invites.total(invites.robin) == 1
    await invites.set(keep_leavers=False)
    assert await invites.status(member) == "lost" and await invites.total(invites.robin) == 0


async def test_leaving_early_and_coming_back(invites):
    member = await invites.arrive("Ada", invites.by_robin)
    await invites.later(5)
    await invites.leave(member)
    await invites.later(5)
    assert await invites.status(member) == "left" and await invites.total(invites.robin) == 0
    # The first inviter keeps them, and the days start again.
    await invites.come_back(member, invites.by_kim)
    assert await invites.inviter(member) == invites.robin.id
    await invites.later(6)
    assert await invites.status(member) == "waiting"
    await invites.later(1)
    assert await invites.total(invites.robin) == 1 and await invites.total(invites.kim) == 0
    await invites.leave(member)
    await invites.come_back(member, invites.by_robin)
    await invites.later(30)
    assert await invites.total(invites.robin) == 1


async def test_cheats_do_not_count(invites):
    young = await invites.arrive("Ada", invites.by_robin, age_days=2)
    before = await invites.arrive("Ben", invites.by_robin, rejoined=True)
    await invites.later(400)
    assert await invites.status(young) == "young" and await invites.status(before) == "returned"
    assert await invites.total(invites.robin) == 0


async def test_needed_role_and_rules(invites):
    verified = invites.guild.role("Verified")
    await invites.set(who="role", stay_days=0)
    member = await invites.arrive("Ada", invites.by_robin)
    assert "Choose the role" in (await invites.call("GET", "/overview"))["problems"][0]
    await invites.set(need_role_id=verified)
    await invites.look()
    found = await invites.service.who_invited(member)
    assert (found["status"], found["explanation"]) == ("waiting", "Needs the Verified role first")
    member.roles.append(verified)
    member.pending = True
    await invites.look()
    assert await invites.total(invites.robin) == 0
    member.pending = False
    await invites.look()
    assert await invites.total(invites.robin) == 1
    invites.robin.roles = []
    await invites.service.set_reward(invites.bronze, 1)
    await invites.look()
    assert invites.bronze not in invites.robin.roles  # Robin is not verified.
    await invites.call("POST", "/rewards", {"id": str(verified.id), "invites": 2}, 400)


async def test_verifier_holds_everything_until_decided(invites):
    invites.doppler.install(ROOT / "verifier")
    await invites.set(stay_days=0)
    await invites.service.set_reward(invites.bronze, 1)
    member = await invites.arrive("Ada", invites.by_robin)
    assert await invites.status(member) == "waiting" and not invites.robin.roles
    assert "Verifier" in (await invites.call("GET", "/overview"))["problems"][0]
    await invites.set(who="always")
    await invites.look()
    assert invites.robin.roles == [invites.bronze]


# ----------------------------------------------------------------- rewards


async def test_rewards_announcements_and_log(invites):
    await invites.set(announce_channel_id=invites.news, log_channel_id=invites.staff_log)
    await invites.service.set_reward(invites.bronze, 1)
    await invites.service.set_reward(invites.gold, 2)
    people = [await invites.arrive(name, invites.by_robin) for name in ("Ada", "Ben", "Cleo")]
    assert "invited by **Robin**. Counts in 7 days" in invites.staff_log.messages[0].content
    await invites.leave(people.pop())
    assert "so the invite does not count" in invites.staff_log.messages[-1].content
    assert not invites.robin.roles
    await invites.later(7)
    assert invites.robin.roles == [invites.bronze, invites.gold]
    assert "Robin** has 2 invites" in invites.staff_log.messages[-1].content
    assert [message.content for message in invites.news.messages] == [
        f"🎉 {invites.robin.mention} earned the **Gold** role. Invites so far: **2**"
    ]
    await invites.look()
    assert len(invites.news.messages) == 1


async def test_rewards_follow_the_number(invites):
    await invites.service.set_reward(invites.bronze, 1)
    await invites.service.set_reward(invites.gold, 5)
    await invites.command("invite-admin bonus", invites.admin, member=invites.kim, number=5)
    await invites.look()
    assert invites.kim.roles == [invites.bronze, invites.gold]
    await invites.set(stack="highest")
    await invites.look()
    assert invites.kim.roles == [invites.gold]
    await invites.command("invite-admin bonus", invites.admin, member=invites.kim, number=-2)
    await invites.look()
    assert invites.kim.roles == [invites.bronze]
    await invites.set(demote=False)
    await invites.command("invite-admin bonus", invites.admin, member=invites.kim, number=-3)
    await invites.look()
    assert invites.kim.roles == [invites.bronze] and await invites.total(invites.kim) == 0


async def test_roles_that_others_gave_or_took(invites):
    invites.robin.roles = [invites.gold]
    await invites.service.set_reward(invites.bronze, 1)
    await invites.service.set_reward(invites.gold, 50)
    await invites.service.change_bonus(invites.robin, 1, add=False)
    await invites.look()
    assert invites.robin.roles == [invites.gold, invites.bronze]
    invites.robin.roles.remove(invites.bronze)  # Staff took it away.
    await invites.look()
    assert invites.robin.roles == [invites.gold]
    await invites.set(announce_channel_id=invites.news)
    await invites.leave(invites.robin)
    await invites.come_back(invites.robin)
    assert invites.robin.roles == [invites.bronze] and not invites.news.messages


async def test_unusable_roles(invites):
    staff = invites.guild.role("Mods", permissions=discord.Permissions(kick_members=True).value)
    high = invites.guild.role("High", position=20)
    assert "staff permissions" in (
        await invites.call("POST", "/rewards", {"id": str(staff.id), "invites": 1}, 400)
    )["message"]
    await invites.call("POST", "/rewards", {"id": str(invites.guild.id), "invites": 1}, 400)
    answer = await invites.call("POST", "/rewards", {"id": str(high.id), "invites": 1})
    assert "above @High" in answer["rewards"][0]["problem"]
    assert str(staff.id) not in [role["id"] for role in answer["roles"]]
    await invites.service.change_bonus(invites.robin, 1, add=False)
    await invites.look()
    assert not invites.robin.roles


async def test_refused_role_is_reported_and_tried_again(invites):
    await invites.service.set_reward(invites.bronze, 1)
    await invites.service.change_bonus(invites.robin, 1, add=False)
    invites.robin.role_error = fakes.forbidden()
    await invites.look()
    assert "403" in (await invites.call("GET", "/overview"))["failure"]
    invites.robin.role_error = None
    await invites.look()
    assert invites.robin.roles == [invites.bronze]
    assert (await invites.call("GET", "/overview"))["failure"] is None


# ------------------------------------------------------- commands, the page


async def test_member_commands(invites):
    await invites.service.set_reward(invites.gold, 3)
    await invites.service.change_bonus(invites.robin, 1, add=False)
    await invites.arrive("Ada", invites.by_robin)
    shown = (await invites.command("invites", invites.robin)).embed.description
    assert "**1 invite**, place #1" in shown and "1 still waiting" in shown
    assert f"2 more invites to get <@&{invites.gold.id}>" in shown
    board = (await invites.command("invite-leaderboard", invites.kim)).embed
    assert "🥇 Robin" in board.description
    assert "only 1 page" in (await invites.command("invite-leaderboard", invites.kim, page=9)).last


async def test_staff_commands(invites):
    member = await invites.arrive("Ada")
    for name, arguments in (
        ("invite-admin who", {"member": member}), ("invite-admin assign", {"member": member, "inviter": member}),
        ("invite-admin bonus", {"member": member, "number": 1}), ("invite-reward list", {}),
        ("invite-reward add", {"invites": 1, "role": invites.gold}), ("invite-reward remove", {"role": invites.gold}),
    ):
        assert "Manage Server" in (await invites.command(name, invites.kim, **arguments)).last
    assert "not known" in (await invites.command("invite-admin who", invites.admin, member=member)).last
    assign = {"member": member, "inviter": invites.kim}
    assert "Counts in" in (await invites.command("invite-admin assign", invites.admin, **assign)).last
    # Also somebody who was here long before the plugin.
    await invites.command("invite-admin assign", invites.admin, member=invites.robin, inviter=invites.kim)
    await invites.look()
    assert await invites.total(invites.kim) == 1
    assert "themselves" in (await invites.command("invite-admin assign", invites.admin, member=member,
                                                  inviter=member)).last
    assert "✅" in (await invites.command("invite-reward add", invites.admin, invites=1, role=invites.gold)).last
    boss = invites.admin.roles[0]
    assert "below your own" in (await invites.command("invite-reward add", invites.admin, invites=1, role=boss)).last
    assert "1 invite:" in (await invites.command("invite-reward list", invites.admin)).last
    assert "no longer" in (await invites.command("invite-reward remove", invites.admin, role=invites.gold)).last


async def test_void_and_reset(invites):
    await invites.set(stay_days=0)
    await invites.service.set_reward(invites.bronze, 1)
    member = await invites.arrive("Ada", invites.by_robin)
    assert invites.robin.roles == [invites.bronze]
    await invites.call("POST", "/joins/void", {"id": str(member.id), "void": True})
    await invites.look()
    assert await invites.status(member) == "void" and not invites.robin.roles
    await invites.call("POST", "/joins/void", {"id": str(member.id), "void": False})
    await invites.look()
    assert invites.robin.roles == [invites.bronze]
    await invites.call("POST", "/reset", {}, 400)
    await invites.call("POST", "/reset", {"confirm": True})
    await invites.look()
    assert not invites.robin.roles and (await invites.call("GET", "/leaderboard"))["total"] == 0
    await invites.leave(member)
    await invites.come_back(member, invites.by_robin)
    assert await invites.total(invites.robin) == 0
    await invites.arrive("Ben", invites.by_robin)
    assert await invites.total(invites.robin) == 1


async def test_lists(invites):
    ada = await invites.arrive("Ada", invites.by_robin)
    await invites.arrive("Ben", invites.by_kim, age_days=1)
    cleo = await invites.arrive("Cleo")
    await invites.leave(ada)
    for show, names in (("all", 3), ("counted", 0), ("waiting", 0), ("not", 2), ("unknown", 1)):
        assert (await invites.call("GET", f"/joins?show={show}"))["total"] == names, show
    found = await invites.call("GET", f"/joins?inviter={invites.robin.id}")
    assert [join["id"] for join in found["joins"]] == [str(ada.id)] and found["inviter"]["name"] == "Robin"
    assert not found["joins"][0]["present"]
    assert (await invites.call("GET", "/leaderboard"))["total"] == 2
    assert (await invites.call("GET", "/leaderboard?q=cle"))["members"][0]["id"] == str(cleo.id)
    await invites.call("POST", "/joins/void", {"id": str(cleo.id), "void": True}, 400)


async def test_bad_requests(invites):
    for path in ("/joins?show=x", "/joins?inviter=-1", "/joins?inviter=99999999999999999999", "/joins?page=0",
                 "/leaderboard?page=x", "/leaderboard?q=" + "a" * 101):
        await invites.call("GET", path, status=400)
    robin = str(invites.robin.id)
    for path, body in (
        ("/bonus", {"id": robin, "bonus": True}), ("/bonus", {"id": robin, "bonus": 1.5}), ("/bonus", []),
        ("/bonus", {"id": invites.robin.id, "bonus": 1}), ("/bonus", {"id": robin, "bonus": 100_001}),
        ("/rewards", {"id": str(invites.gold.id), "invites": 0}), ("/rewards", {"id": "", "invites": 1}),
        ("/joins/void", {"id": robin, "void": 1}), ("/rewards/delete", {"id": None}),
    ):
        await invites.call("POST", path, body, 400)
    await invites.call("POST", "/bonus", {"id": "5", "bonus": 1}, 404)
    await invites.call("POST", "/rewards", {"id": "5", "invites": 1}, 404)
    await invites.call("POST", "/rewards/delete", {"id": "5"}, 404)
    await invites.call("POST", "/joins/void", {"id": "5", "void": True}, 404)
    await invites.call("PUT", "/settings", {"values": {"stay_days": 366}}, 400)


async def test_settings_out_of_range_are_brought_back(invites):
    await invites.set(stay_days=-5, min_account_days=10**9)
    config = await invites.service.config()
    assert config.stay == 0 and config.min_age == 365 * DAY


async def test_while_the_bot_connects(invites):
    invites.bot.online.clear()
    assert (await invites.call("GET", "/overview"))["connected"] is False
    await invites.call("GET", "/leaderboard", status=503)
    await invites.call("GET", "/joins", status=503)
    assert (await invites.call("GET", "/rewards"))["connected"] is False
    await invites.look()


async def test_background_tasks(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "invites")
    assert await doppler.registry.load("invites"), doppler.registry.errors
    await asyncio.sleep(0.1)
    await harness.set(stay_days=0)
    await harness.service.set_reward(harness.bronze, 1)
    await harness.arrive("Ada", harness.by_robin, look=False)
    for _ in range(50):
        await asyncio.sleep(0.1)
        if harness.robin.roles:
            break
    assert harness.robin.roles == [harness.bronze]
    service = harness.service
    await doppler.registry.unload("invites")
    assert all(task.done() for task in service._tasks)


async def test_reloads_and_untrusted_source(invites):
    await invites.arrive("Ada", invites.by_robin)
    for _ in range(2):
        await invites.registry.unload("invites")
        assert invites.bot.tree.get_commands() == []
        await invites.load()
    assert (await invites.call("GET", "/joins"))["total"] == 1
    await invites.registry.unload("invites")
    invites.doppler.set_trusted(False)
    await invites.load()
    await invites.call("GET", "/overview", status=404)
    ben = await invites.arrive("Ben", invites.by_robin)
    assert await invites.inviter(ben) == invites.robin.id


async def test_fixture_matches_the_answers(invites):
    await invites.arrive("Ada", invites.by_robin)
    await invites.service.set_reward(invites.bronze, 1)
    sample = json.loads(FIXTURE.read_text(encoding="utf-8"))["endpoints"]
    for path in ("/overview", "/leaderboard", "/joins", "/rewards", "/settings"):
        real, shown = await invites.call("GET", path), sample[f"GET {path}"]
        assert set(real) == set(shown), path
        for key, value in real.items():
            if isinstance(value, list) and value and isinstance(value[0], dict):
                assert set(value[0]) == set(shown[key][0]), (path, key)
    assert [field["key"] for field in real["fields"]] == [field["key"] for field in shown["fields"]]
