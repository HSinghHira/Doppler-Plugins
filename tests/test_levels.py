import asyncio
import base64
import copy
import json
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT
from test_welcome import Avatar

from levels import card, curve, design, font, messages, png

ANSWERS = json.loads((ROOT / "tests" / "fixtures" / "levels.json").read_text(encoding="utf-8"))


class Member(fakes.Member):
    def __init__(self, guild, name, **options):
        super().__init__(guild, name, **options)
        self.name = name.lower()
        self.display_avatar = Avatar(f"https://cdn.example/{self.id}.png")
        self.inbox, self.closed = [], False

    async def remove_roles(self, role, *, reason):
        if self.role_error:
            raise self.role_error
        self.roles.remove(role)

    async def send(self, content, *, allowed_mentions, file=None):
        if self.closed:
            raise fakes.forbidden()
        self.inbox.append((content, file))


class Harness:
    """Drives Levels through the messages, commands and endpoints people use."""

    def __init__(self, doppler, http):
        self.doppler, self._http = doppler, http
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self.guild.name = "The Den"
        self.chat, self.news = self.guild.channel("chat"), self.guild.channel("news")
        self.bronze, self.gold = self.guild.role("Bronze"), self.guild.role("Gold")
        self.guild.me.roles = [self.guild.role("Doppler", position=9)]
        self.guild.me.guild_permissions = discord.Permissions(manage_roles=True)
        self.guild.me.bot = True
        self.robin, self.kim = Member(self.guild, "Robin"), Member(self.guild, "Kim")
        self.admin = Member(self.guild, "Sam", manage_guild=True, roles=[self.guild.role("Boss", position=8)])
        self.guild.members = [self.guild.me, self.robin, self.kim, self.admin]

    plugin = property(lambda self: self.registry.loaded["levels"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, getattr(value, "id", value))

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events.get(f"on_{name}", []):
            await listener(*arguments)

    async def write(self, member, channel=None, later=True, **options):
        """Send a message, by default more than a minute after the last one."""
        if later:
            await self.store.db.execute("UPDATE members SET earned_at = earned_at - 60")
        message = SimpleNamespace(**{
            "author": member, "guild": self.guild, "channel": channel or self.chat, "webhook_id": None,
            "type": discord.MessageType.default, **options,
        })
        await self.event("message", message)

    async def xp(self, member):
        return (await self.store.get(member.id))["xp"]

    async def call(self, method, path, body=None, status=200):
        options = {} if body is None else {"json": body}
        async with self._http.request(method, f"/levels{path}", **options) as response:
            answer = await response.json()
            assert response.status == status, answer
            return answer

    async def command(self, name, user, **arguments):
        cog = self.bot.get_cog("LevelsCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = Interaction(user, self.chat)
        try:
            for check in command.checks:
                if "cooldown" not in check.__qualname__:
                    await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction


class Interaction(fakes.Interaction):
    sent = None

    async def _send(self, content=None, **options):
        self.sent = options
        await super()._send(content, **options)


@pytest.fixture
async def levels(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "levels")
    assert await doppler.registry.load("levels"), doppler.registry.errors
    return harness


# ------------------------------------------------------------------- earning


def test_curve():
    assert [curve.step(level) for level in range(4)] == [100, 155, 220, 295]
    for level in (1, 2, 37, curve.MAX_LEVEL):
        assert curve.level_at(curve.STARTS[level]) == level
        assert curve.level_at(curve.STARTS[level] - 1) == level - 1
    assert curve.level_at(0) == 0
    assert curve.progress(120) == {"level": 1, "into": 20, "needed": 155}


@pytest.mark.parametrize("number, text", [
    (0, "0"), (9_999, "9,999"), (10_000, "10K"), (12_345, "12.3K"), (999_999, "999.9K"), (2_500_000, "2.5M"),
])
def test_short_numbers(number, text):
    assert messages.short(number) == text


async def test_xp_once_per_minute(levels):
    await levels.write(levels.robin)
    first = await levels.xp(levels.robin)
    assert 15 <= first <= 25
    await asyncio.gather(*(levels.write(levels.robin, later=False) for _ in range(5)))
    assert await levels.xp(levels.robin) == first
    assert (await levels.store.get(levels.robin.id))["messages"] == 6
    await levels.write(levels.robin)
    assert first + 15 <= await levels.xp(levels.robin) <= first + 25


async def test_simultaneous_first_messages_count_once(levels):
    await asyncio.gather(*(levels.write(levels.robin, later=False) for _ in range(4)))
    assert await levels.xp(levels.robin) <= 25


async def test_rate(levels):
    await levels.set(xp_rate="3")
    await levels.write(levels.robin)
    assert 45 <= await levels.xp(levels.robin) <= 75


async def test_who_earns_nothing(levels):
    robot = Member(levels.guild, "Robot")
    robot.bot = True
    await levels.write(robot)
    levels.robin.pending = True
    await levels.write(levels.robin)
    levels.robin.pending = False
    await levels.write(levels.robin, webhook_id=5)
    await levels.write(levels.robin, guild=None)
    await levels.write(levels.robin, type=discord.MessageType.new_member)
    await levels.write(SimpleNamespace(bot=False, id=1))  # Has left meanwhile.
    assert await levels.store.all() == []


async def test_excluded_channels_threads_categories_and_roles(levels):
    category = levels.guild.category("Games")
    levels.news.category_id = category.id
    thread = fakes.Thread(levels.chat, "talk", discord.ChannelType.public_thread, True)
    for item, kind in ((levels.chat, "channel"), (category, "channel"), (levels.gold, "role")):
        await levels.call("POST", "/excluded", {"kind": kind, "id": str(item.id)})
    for channel in (levels.chat, thread, levels.news):
        await levels.write(levels.robin, channel)
    other = levels.guild.channel("other")
    levels.kim.roles.append(levels.gold)
    await levels.write(levels.kim, other)
    assert await levels.store.all() == []

    assert await levels.registry.reload("levels")
    listed = (await levels.call("GET", "/excluded"))["excluded"]
    assert {row["name"] for row in listed} == {"chat", "Games", "Gold"}
    for row in listed:
        await levels.call("POST", "/excluded/delete", {"id": row["id"]})
    await levels.write(levels.robin, thread)
    await levels.write(levels.kim, other)
    assert await levels.xp(levels.robin) and await levels.xp(levels.kim)


# ----------------------------------------------------------------- level-ups


async def almost(levels, member, level=1):
    """One message short of a level."""
    await levels.store.set_xp(member.id, curve.STARTS[level] - 1)


async def test_level_up_is_announced_with_a_card(levels):
    await almost(levels, levels.robin, 3)
    await levels.write(levels.robin)
    (message,) = levels.chat.messages
    assert message.content == f"Well done {levels.robin.mention}, you are now **level 3**!"
    assert message.allowed_mentions.users == [levels.robin] and not message.allowed_mentions.everyone
    assert png.size(message.file.fp.read()) == (design.WIDTH, design.HEIGHT)
    await levels.write(levels.robin)
    assert len(levels.chat.messages) == 1


async def test_where_level_ups_go(levels):
    for number, (where, expected) in enumerate((("off", 0), ("private", 0), ("channel", 1)), start=1):
        await levels.set(announce=where, announce_channel_id=levels.news, announce_style="text")
        await almost(levels, levels.robin, number)
        await levels.write(levels.robin)
        assert (len(levels.chat.messages), len(levels.news.messages)) == (0, expected)
    assert len(levels.robin.inbox) == 1 and levels.robin.inbox[0][1] is None
    assert levels.news.messages[0].file is None

    await levels.set(announce="private")
    levels.robin.closed = True
    await almost(levels, levels.robin, 9)
    await levels.write(levels.robin)
    assert (await levels.call("GET", "/overview"))["failure"] is None


async def test_missing_permissions(levels):
    levels.chat.deny(levels.guild.me, "attach_files")
    await almost(levels, levels.robin)
    await levels.write(levels.robin)
    assert levels.chat.messages[0].file is None

    levels.chat.deny(levels.guild.me, "send_messages")
    await almost(levels, levels.robin, 4)
    await levels.write(levels.robin)
    assert len(levels.chat.messages) == 1
    assert "Send Messages" in (await levels.call("GET", "/overview"))["failure"]
    assert curve.level_at(await levels.xp(levels.robin)) == 4

    await levels.set(announce="channel", announce_channel_id=0)
    assert "Choose the level-up channel" in (await levels.call("GET", "/overview"))["problems"][0]


async def test_card_failure_still_posts_the_message(levels, monkeypatch):
    async def broken(*_):
        raise RuntimeError
    monkeypatch.setattr(levels.service.cards, "for_member", broken)
    await almost(levels, levels.robin)
    await levels.write(levels.robin)
    assert levels.chat.messages[0].file is None
    assert "is level 1" in (await levels.command("rank", levels.robin)).last


async def test_names_cannot_do_harm(levels):
    levels.robin.display_name = "@everyone **{server}** https://x.example"
    await levels.set(announce_message="{name} {level}", announce_style="text")
    await almost(levels, levels.robin)
    await levels.write(levels.robin)
    text = levels.chat.messages[0].content
    assert "@everyone" not in text and "**" not in text and "https://" not in text and "The Den" not in text


# ------------------------------------------------------------------- rewards


async def reward(levels, role, level):
    return await levels.call("POST", "/rewards", {"id": str(role.id), "level": level})


async def test_rewards_stack_and_are_taken_back(levels):
    await reward(levels, levels.bronze, 1)
    await reward(levels, levels.gold, 5)
    await almost(levels, levels.robin)
    await levels.write(levels.robin)
    assert levels.robin.roles == [levels.bronze]
    await levels.command("give-xp", levels.admin, member=levels.robin, amount=5000)
    assert levels.robin.roles == [levels.bronze, levels.gold]
    await levels.command("remove-xp", levels.admin, member=levels.robin, amount=4000)
    assert levels.robin.roles == [levels.bronze]
    await levels.set(demote=False)
    await levels.command("remove-xp", levels.admin, member=levels.robin, amount=curve.MAX_XP)
    assert levels.robin.roles == [levels.bronze] and await levels.xp(levels.robin) == 0


async def test_only_the_highest_reward(levels):
    await levels.set(stack="highest")
    await reward(levels, levels.bronze, 1)
    await reward(levels, levels.gold, 5)
    for xp, expected in ((200, levels.bronze), (5000, levels.gold), (200, levels.bronze)):
        await levels.service.change_xp(levels.robin, "set", xp)
        assert levels.robin.roles == [expected]
    await levels.set(demote=False)
    await levels.service.change_xp(levels.robin, "set", 5000)
    await levels.service.change_xp(levels.robin, "set", 200)
    assert levels.robin.roles == [levels.gold]


async def test_roles_from_staff_are_respected(levels):
    await reward(levels, levels.bronze, 1)
    await reward(levels, levels.gold, 50)
    levels.robin.roles.append(levels.gold)  # By hand, without the level.
    await levels.service.change_xp(levels.robin, "set", 200)
    assert set(levels.robin.roles) == {levels.gold, levels.bronze}
    levels.robin.roles.remove(levels.bronze)  # Taken away by hand.
    await levels.write(levels.robin)
    assert levels.robin.roles == [levels.gold]


async def test_returning_members_get_their_rewards_again(levels):
    await reward(levels, levels.bronze, 1)
    await levels.service.change_xp(levels.robin, "set", 200)
    levels.robin.roles = []
    levels.robin.pending = True
    await levels.event("member_join", levels.robin)
    assert levels.robin.roles == []
    before = SimpleNamespace(roles=[], pending=True)
    levels.robin.pending = False
    await levels.event("member_update", before, levels.robin)
    assert levels.robin.roles == [levels.bronze]


async def test_verifier_is_not_bypassed(levels):
    levels.doppler.install(ROOT / "verifier")  # Installed, but not running.
    verified = levels.guild.role("Verified")
    await reward(levels, levels.bronze, 1)
    await levels.service.change_xp(levels.robin, "set", 200)
    assert levels.robin.roles == []
    assert "Verifier" in (await levels.call("GET", "/overview"))["problems"][0]

    await levels.set(who="role", need_role_id=verified)
    await levels.write(levels.robin)
    assert await levels.xp(levels.robin) == 200 and levels.robin.roles == []
    levels.robin.roles.append(verified)
    await levels.event("member_update", SimpleNamespace(roles=[], pending=False), levels.robin)
    assert levels.robin.roles == [verified, levels.bronze]
    await levels.set(need_role_id=0)
    assert "nobody earns XP" in (await levels.call("GET", "/overview"))["problems"][0]
    await levels.set(who="always")
    await levels.service.change_xp(levels.kim, "set", 200)
    assert levels.kim.roles == [levels.bronze]


async def test_roles_that_cannot_be_rewards(levels):
    staff = levels.guild.role("Staff", permissions=discord.Permissions(kick_members=True).value)
    managed = levels.guild.role("Booster")
    managed.managed = True
    offered = {role["id"] for role in (await levels.call("GET", "/rewards"))["roles"]}
    assert str(levels.gold.id) in offered and not offered & {str(staff.id), str(managed.id)}
    for role in (staff, managed, levels.guild.everyone):
        answer = await levels.call("POST", "/rewards", {"id": str(role.id), "level": 1}, status=400)
        assert "cannot be a reward" in answer["message"]
    await levels.call("POST", "/rewards", {"id": "1", "level": 1}, status=404)

    # It becomes a staff role later on.
    await reward(levels, levels.bronze, 1)
    levels.bronze._permissions = staff._permissions
    await levels.service.change_xp(levels.robin, "set", 200)
    assert levels.robin.roles == []
    assert "Kick Members" in (await levels.call("GET", "/rewards"))["rewards"][0]["problem"]


async def test_update_everyone(levels):
    await levels.service.change_xp(levels.robin, "set", 200)
    await levels.service.change_xp(levels.kim, "set", 200)
    await reward(levels, levels.bronze, 1)
    await levels.call("POST", "/apply", {})
    await levels.call("POST", "/apply", {}, status=409)
    await levels.service._apply_task
    assert levels.robin.roles == levels.kim.roles == [levels.bronze]
    progress = (await levels.call("GET", "/overview"))["progress"]
    assert progress == {"running": False, "total": 2, "done": 2, "error": None}

    levels.robin.role_error = levels.kim.role_error = fakes.forbidden()
    await levels.call("POST", "/reset-all", {"confirm": True})
    await levels.call("POST", "/apply", {})
    await levels.service._apply_task
    assert "403" in (await levels.call("GET", "/overview"))["progress"]["error"]
    assert levels.robin.roles == [levels.bronze]


async def test_removing_a_reward_leaves_roles(levels):
    await reward(levels, levels.bronze, 1)
    await levels.service.change_xp(levels.robin, "set", 200)
    assert (await levels.call("POST", "/rewards/delete", {"id": str(levels.bronze.id)}))["rewards"] == []
    await levels.service.change_xp(levels.robin, "set", 0)
    assert levels.robin.roles == [levels.bronze]


# ------------------------------------------------------------------ commands


async def test_rank_command(levels):
    assert "no rank yet" in (await levels.command("rank", levels.robin)).last
    await levels.service.change_xp(levels.robin, "set", 200)
    shown = await levels.command("rank", levels.kim, member=levels.robin)
    assert shown.sent["ephemeral"] is False
    assert png.size(shown.sent["file"].fp.read()) == (design.WIDTH, design.HEIGHT)
    assert "Bots" in (await levels.command("rank", levels.robin, member=levels.guild.me)).last


async def test_levels_command_turns_pages(levels):
    assert "Nobody" in (await levels.command("levels", levels.robin)).sent["embed"].description
    for number in range(23):
        member = Member(levels.guild, f"Guest{number:02}")
        levels.guild.members.append(member)
        await levels.store.set_xp(member.id, 1000 - number)
    await levels.store.set_xp(123, 9999)  # Has left.
    shown = await levels.command("levels", levels.robin)
    embed = shown.sent["embed"]
    assert embed.description.startswith("🥇 Guest00") and "**#10** Guest09" in embed.description
    assert embed.footer.text == "Page 1 of 3" and shown.view.previous.disabled
    turned = Interaction(levels.robin, levels.chat)
    await shown.view.next.callback(turned)
    assert "**#11** Guest10" in turned.sent["embed"].description
    assert not await shown.view.interaction_check(Interaction(levels.kim, levels.chat))
    last = await levels.command("levels", levels.robin, page=99)
    assert last.sent["embed"].footer.text == "Page 3 of 3"

    view = shown.view
    assert await levels.registry.unload("levels")
    assert view.is_finished()


async def test_staff_commands_need_permission(levels):
    for name, arguments in (
        ("give-xp", {"member": levels.robin, "amount": 5}), ("remove-xp", {"member": levels.robin, "amount": 5}),
        ("level-reward add", {"level": 1, "role": levels.gold}), ("level-reward remove", {"role": levels.gold}),
        ("level-reward list", {}),
    ):
        assert "Manage Server" in (await levels.command(name, levels.kim, **arguments)).last
    assert await levels.store.all() == [] and levels.service.rewards == {}


async def test_reward_commands(levels):
    boss = levels.admin.roles[0]
    assert "below your own" in (await levels.command("level-reward add", levels.admin, level=2, role=boss)).last
    assert "✅" in (await levels.command("level-reward add", levels.admin, level=2, role=levels.gold)).last
    assert f"**Level 2:** <@&{levels.gold.id}>" in (await levels.command("level-reward list", levels.admin)).last
    assert "✅" in (await levels.command("level-reward remove", levels.admin, role=levels.gold)).last
    assert "not a reward" in (await levels.command("level-reward remove", levels.admin, role=levels.gold)).last


# ----------------------------------------------------------------- dashboard


async def test_leaderboard_page(levels):
    await levels.service.change_xp(levels.robin, "set", 200)
    await levels.store.set_xp(123, 9999)
    board = await levels.call("GET", "/leaderboard")
    assert board["total"] == 1 and board["gone"] == 1
    assert board["members"][0] == {
        "id": str(levels.robin.id), "name": "Robin", "username": "robin", "rank": 1, "xp": 200, "messages": 0,
        "level": 1, "into": 100, "needed": 155,
    }
    (kim,) = (await levels.call("GET", "/leaderboard?q=KIM"))["members"]
    assert kim["rank"] is None and kim["xp"] == 0
    changed = await levels.call("POST", "/xp", {"id": kim["id"], "action": "give", "amount": 300})
    assert changed["member"]["xp"] == 300 and changed["member"]["rank"] == 1
    assert await levels.call("POST", "/forget", {}) == {"forgotten": 1}
    assert (await levels.call("GET", "/leaderboard"))["gone"] == 0
    await levels.call("POST", "/reset-all", {}, status=400)
    await levels.call("POST", "/reset-all", {"confirm": True})
    assert (await levels.call("GET", "/leaderboard"))["total"] == 0


async def test_bad_requests(levels):
    robin = str(levels.robin.id)
    for body in (
        {}, [], {"id": robin, "action": "give", "amount": True}, {"id": robin, "action": "give", "amount": 0},
        {"id": robin, "action": "give", "amount": curve.MAX_XP + 1}, {"id": robin, "action": "x", "amount": 1},
        {"id": robin, "action": [], "amount": 1}, {"id": levels.robin.id, "action": "give", "amount": 1},
        {"id": "²", "action": "give", "amount": 1}, {"id": "9" * 5000, "action": "give", "amount": 1},
        {"id": str(levels.guild.me.id), "action": "give", "amount": 1},
    ):
        await levels.call("POST", "/xp", body, status=400)
    await levels.call("POST", "/xp", {"id": "12", "action": "give", "amount": 1}, status=404)
    for level in (0, curve.MAX_LEVEL + 1, "1", 1.5, None):
        await levels.call("POST", "/rewards", {"id": str(levels.gold.id), "level": level}, status=400)
    for body in ({"kind": "user", "id": "1"}, {"kind": [], "id": "1"}, {"kind": "role", "id": 1}):
        await levels.call("POST", "/excluded", body, status=400)
    await levels.call("POST", "/excluded", {"kind": "role", "id": str(levels.guild.id)}, status=404)
    for query in ("page=0", "page=x", "page=" + "9" * 5000, "q=" + "x" * 101):
        await levels.call("GET", f"/leaderboard?{query}", status=400)


async def test_not_connected(levels):
    levels.bot.online.clear()
    await levels.call("GET", "/leaderboard", status=503)
    for path in ("/overview", "/rewards", "/excluded"):
        assert (await levels.call("GET", path))["connected"] is False
    await levels.call("POST", "/rewards", {"id": "1", "level": 1}, status=503)


async def test_untrusted_works_in_discord(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "levels")
    doppler.set_trusted(False)
    assert await doppler.registry.load("levels")
    await almost(harness, harness.robin)
    await harness.write(harness.robin)
    assert len(harness.chat.messages) == 1
    await harness.call("GET", "/overview", status=404)
    (entry,) = await doppler.registry.describe()
    assert len(entry["settings_schema"]) == sum(not setting.hidden for setting in harness.plugin.SETTINGS)


async def test_reload_keeps_everything(levels):
    await reward(levels, levels.bronze, 1)
    await levels.service.change_xp(levels.robin, "set", 200)
    for _ in range(2):
        assert await levels.registry.reload("levels")
    assert levels.service.rewards == {levels.bronze.id: 1}
    assert await levels.xp(levels.robin) == 200
    await levels.write(levels.robin)
    assert (await levels.store.get(levels.robin.id))["messages"] == 1  # One listener, not several.


# --------------------------------------------------------------------- cards


@pytest.mark.parametrize("kind", design.KINDS)
async def test_every_layout_is_valid_and_drawn(levels, kind):
    for layout in design.LAYOUTS[kind].values():
        assert design.clean(layout["design"], card.SAMPLES, font.FONTS, ()) == layout["design"]
        answer = await levels.call("POST", "/preview", {"kind": kind, "design": layout["design"], "sample": "otis"})
        assert png.size(base64.b64decode(answer["image"].split(",")[1])) == (design.WIDTH, design.HEIGHT)
        assert answer["left_out"] == ""
    assert ("level 1" in answer["message"]) is (kind == "levelup")


def test_progress_bar():
    chosen = copy.deepcopy(design.default("rank"))
    chosen |= {"background": {"kind": "color", "color": "#000000"}, "dim": 0, "panel": 0, "texts": []}
    chosen["avatar"]["show"] = False
    chosen["bar"] |= {
        "x": 50, "y": 60, "width": 200, "height": 20, "color": "#ff0000", "back": "#0000ff", "opacity": 100,
    }

    def colors(done):
        data = png.decode(card.render(chosen, {}, (1, 1, b"\0\0\0"), done))[2]
        return [tuple(data[(60 * design.WIDTH + x) * 3:][:3]) for x in (48, 65, 145, 155, 245, 252)]

    black, red, blue = (0, 0, 0), (255, 0, 0), (0, 0, 255)
    assert colors(0) == [black, blue, blue, blue, blue, black]
    assert colors(0.5) == [black, red, red, blue, blue, black]
    assert colors(1) == [black, red, red, red, red, black]
    chosen["bar"]["show"] = False
    assert set(colors(1)) == {black}


async def test_designs_are_saved_and_checked(levels):
    chosen = copy.deepcopy(design.default("levelup"))
    chosen["bar"]["show"] = True
    await levels.call("PUT", "/design", {"kind": "levelup", "design": chosen})
    designs = (await levels.call("GET", "/designer"))["designs"]
    assert designs["levelup"] == chosen and designs["rank"] == design.default("rank")
    bar = chosen["bar"]
    for part in (None, {}, {**bar, "height": 0}, {**bar, "round": 1}, {**bar, "color": "red"}):
        await levels.call("PUT", "/design", {"kind": "rank", "design": {**chosen, "bar": part}}, status=400)
    for kind in ("welcome", [], None):
        await levels.call("PUT", "/design", {"kind": kind, "design": chosen}, status=400)


async def test_uploaded_background(levels):
    picture = png.encode(design.WIDTH, design.HEIGHT, bytes((9, 9, 9)) * design.WIDTH * design.HEIGHT)
    upload = await levels.call("POST", "/backgrounds", {"name": "mine", "data": base64.b64encode(picture).decode()})
    chosen = copy.deepcopy(design.default("rank"))
    chosen["background"] |= {"kind": "upload", "upload": upload["id"]}
    await levels.call("PUT", "/design", {"kind": "rank", "design": chosen})
    refused = await levels.call("POST", "/backgrounds/delete", {"id": upload["id"]}, status=400)
    assert "rank card" in refused["message"]
    wrong = base64.b64encode(png.encode(1, 1, b"abc")).decode()
    await levels.call("POST", "/backgrounds", {"name": "x", "data": wrong}, status=400)
    await levels.service.change_xp(levels.robin, "set", 200)
    assert (await levels.command("rank", levels.robin)).sent["file"]


async def test_cards_from_1_0_0_are_made_smaller(levels):
    old = copy.deepcopy(design.default("rank"))
    old["background"] |= {"kind": "upload", "upload": "abc"}
    old["avatar"] |= {"x": 1000, "y": 300, "size": 320, "ring": 24}
    old["bar"] |= {"x": 0, "y": 0, "width": 1000, "height": 80}
    old["texts"] = [{**old["texts"][0], "x": 500, "y": 150, "size": 140, "width": 1000},
                    {**old["texts"][0], "x": 0, "y": 0, "size": 12, "width": 80}]
    picture = png.encode(1000, 300, (b"\0\xff\0" * 1000) * 300)
    folder = levels.service.cards.folder
    folder.mkdir(parents=True)
    (folder / "abc.png").write_bytes(picture)
    await levels.store.add_background("abc", "mine")
    await levels.store.db.execute("ALTER TABLE designs DROP COLUMN width")
    await levels.store.db.execute("INSERT INTO designs (kind, design) VALUES ('rank', ?)", (json.dumps(old),))
    await levels.store.db.execute("PRAGMA user_version = 1")
    assert await levels.registry.reload("levels")

    offered = await levels.call("GET", "/designer")
    smaller = offered["designs"]["rank"]
    assert design.clean(smaller, card.SAMPLES, font.FONTS, ("abc",)) == smaller
    assert (smaller["avatar"]["x"], smaller["avatar"]["y"], smaller["avatar"]["size"]) == (450, 120, 128)
    assert (smaller["bar"]["width"], smaller["bar"]["height"]) == (450, 32)
    assert [(line["x"], line["y"], line["size"]) for line in smaller["texts"]] == [(225, 60, 63), (0, 0, 8)]
    assert len(offered["uploads"]) == 1

    await levels.call("PUT", "/design", {"kind": "rank", "design": smaller})
    assert (await levels.call("GET", "/designer"))["designs"]["rank"] == smaller  # Not made smaller twice.
    smaller |= {"dim": 0, "panel": 0, "texts": []}
    smaller["avatar"]["show"] = smaller["bar"]["show"] = False
    answer = await levels.call("POST", "/preview", {"kind": "rank", "design": smaller})
    width, height, data = png.decode(base64.b64decode(answer["image"].split(",")[1]))
    assert (width, height) == (450, 120) and data == b"\0\xff\0" * width * height


def test_cover_cuts_the_edges():
    red, green = b"\xff\0\0", b"\0\xff\0"
    side = design.WIDTH // 2
    row = red * side + green * design.WIDTH + red * side
    assert card.cover((design.WIDTH * 2, design.HEIGHT, row * design.HEIGHT)) == \
        green * design.WIDTH * design.HEIGHT


@pytest.mark.parametrize("name", ["png.py", "font.py"])
def test_shared_files_match_welcome(name):
    assert (ROOT / "levels" / name).read_bytes() == (ROOT / "welcome" / name).read_bytes()


async def test_fixture_matches_the_real_answers(levels):
    """The preview only shows what works if its sample answers look like the real ones."""
    await levels.service.change_xp(levels.robin, "set", 200)
    await reward(levels, levels.bronze, 1)
    await levels.call("POST", "/excluded", {"kind": "role", "id": str(levels.gold.id)})
    for path in ("/overview", "/leaderboard", "/rewards", "/excluded", "/designer", "/members", "/settings"):
        real, sample = await levels.call("GET", path), ANSWERS["endpoints"][f"GET {path}"]
        assert set(real) == set(sample), path
        for key, value in real.items():
            if isinstance(value, list) and value and isinstance(value[0], dict):
                assert set(value[0]) == set(sample[key][0]), (path, key)
