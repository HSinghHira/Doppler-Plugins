"""Server Stats: counting, names, the update loop, commands and the page's endpoints."""

import asyncio
import importlib
import json
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

EVERYTHING = discord.Permissions(view_channel=True, manage_channels=True, connect=True)


class _Channel:
    category_id = None
    category = property(lambda self: self.guild.get_channel(self.category_id))
    overwrites = property(lambda self: self.rules)
    members = ()

    def __init__(self, guild, name, category=None, rules=None):
        self.guild, self.id, self.name, self.position = guild, fakes.next_id(), name, len(guild.channels)
        self.category_id = category.id if category else None
        self.rules, self.denied, self.names, self.error, self.delay = dict(rules or {}), {}, [], None, 0

    def permissions_for(self, who):
        return fakes.TextChannel.permissions_for(self, who)

    async def edit(self, *, name, reason):
        """Like discord.py, which only changes the cached channel once Discord's event arrives."""
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        self.names.append(name)
        if not self.guild.late:
            await self.rename(name)
        return SimpleNamespace(name=name)

    async def rename(self, name):
        before, self.name = SimpleNamespace(id=self.id, name=self.name), name
        self.guild.bot.dispatch("guild_channel_update", before, self)

    async def delete(self, *, reason=None):
        await asyncio.sleep(0)
        if self.error:
            raise self.error
        self.guild.channels.remove(self)
        self.guild.bot.dispatch("guild_channel_delete", self)


class Text(_Channel, discord.TextChannel):
    pass


class Voice(_Channel, discord.VoiceChannel):
    pass


class Category(_Channel, discord.CategoryChannel):
    channels = property(lambda self: [c for c in self.guild.channels if c.category_id == self.id])


class Server(fakes.Guild):
    create_error = None
    late = False
    member_count = 1234
    premium_subscription_count, premium_tier = 7, 2
    emojis, stickers = (1, 2, 3), (1,)

    def make(self, kind, name, category=None, rules=None):
        self.channels.append(kind(self, name, category, rules))
        return self.channels[-1]

    async def create_category(self, name, *, overwrites, position, reason):
        await asyncio.sleep(0)
        return self.make(Category, name, None, overwrites)

    async def create_voice_channel(self, name, *, category, overwrites, reason):
        await asyncio.sleep(0)
        if self.create_error:
            raise self.create_error
        return self.make(Voice, name, category, overwrites)


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.guild.__class__ = Server
        self.bot.loop = asyncio.get_running_loop()   # Events need it, and only logging in would set it.
        self.guild.me.guild_permissions = EVERYTHING
        self.vip = self.guild.role("VIP")
        self.staff = fakes.Member(self.guild, "Alex", roles=[self.vip])
        self.staff.guild_permissions = EVERYTHING
        robot = fakes.Member(self.guild, "Robot")
        robot.bot = True
        self.guild.members = [self.staff, fakes.Member(self.guild, "Kim"), robot]
        self.general = self.guild.make(Text, "general")
        self.lounge = self.guild.make(Voice, "Lounge")
        self.lounge.members = [self.staff, robot]
        self.online, self.fetches = 321, 0

        async def fetch_guild(guild_id, *, with_counts):
            self.fetches += 1
            if isinstance(self.online, Exception):
                raise self.online
            return SimpleNamespace(approximate_presence_count=self.online)

        self.bot.fetch_guild = fetch_guild

    plugin = property(lambda self: self.doppler.registry.loaded["serverstats"].instance)
    service = property(lambda self: self.plugin.service)

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/serverstats{path}", **options) as response:
            return response.status, await response.json()

    async def overview(self):
        status, body = await self.call("GET", "/overview")
        assert status == 200
        json.dumps(body, allow_nan=False)
        return body

    async def add(self, kind="members", **body):
        """A new counter's channel and its id."""
        status, answer = await self.call("POST", "/add", {"kind": kind, **body})
        assert status == 200, answer
        channel = self.guild.channels[-1]
        assert channel.name == answer["name"]
        counter = next(c for c in (await self.overview())["counters"] if c["channel_id"] == str(channel.id))
        return channel, counter["id"]

    async def settle(self):
        for _ in range(60):
            await asyncio.sleep(0.001)

    async def command(self, name, *args, user=None, **options):
        interaction = fakes.Interaction(user or self.staff, self.general)
        cog = next(iter(self.bot.cogs.values()))
        command = next(c for c in cog.stats.commands if c.name == name)
        try:
            await command.callback(cog, interaction, *args, **options)
        except Exception as error:
            await cog.cog_app_command_error(interaction, discord.app_commands.CommandInvokeError(command, error))
        return interaction.last


@pytest.fixture
async def stats(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "serverstats")
    assert await doppler.registry.load("serverstats"), doppler.registry.errors
    await harness.settle()
    return harness


@pytest.fixture
def module(stats):
    package = type(stats.plugin).__module__.rpartition(".")[0]
    return lambda name: importlib.import_module(f"{package}.{name}")


# --------------------------------------------------------------------- names

def test_numbers(module):
    show = module("names").show
    assert [show(1234567, style, "normal") for style in ("comma", "dot", "space", "plain", "short")] == [
        "1,234,567", "1.234.567", "1 234 567", "1234567", "1.2M"]
    assert [show(n, "short", "normal") for n in (0, 999, 1000, 1211, 12_345, 99_999, 123_456, 999_999, 10**9)] == [
        "0", "999", "1K", "1.2K", "12.3K", "99.9K", "123K", "999K", "1B"]
    assert show(1234, "comma", "bold") == "𝟏,𝟐𝟑𝟒"


def test_every_number_is_recognised_again(module):
    names = module("names")
    for style in names.FORMATS:
        for digits in names.DIGITS:
            for number in (0, 7, 1234, 56_789_012):
                shown = names.show(number, style, digits)
                name = f"👥 Top 5 | {shown} members"
                assert names.number_in(name, "👥 Top 5 | {count} members") == shown
                assert names.learn(name, shown) == "👥 Top 5 | {count} members"


@pytest.mark.parametrize(("typed", "shown", "template"), [
    ("Team: 12", "12", "Team: {count}"),
    ("Top 12 of 12 people", "12", "Top 12 of {count} people"),
    ("𝐌𝐞𝐦𝐛𝐞𝐫𝐬 𝟏,𝟐𝟑𝟒", "1,234", "𝐌𝐞𝐦𝐛𝐞𝐫𝐬 {count}"),
    ("Our people", "12", "Our people: {count}"),
    ("Our people:", "12", "Our people: {count}"),
    ("Room 112", "12", "Room 112: {count}"),
    ("We are {count} people", "12", "We are {count} people"),
    ("{count}{count}", None, ": {count}"),
    ("x" * 100, "12", "x" * 71 + ": {count}"),
])
def test_learning_from_a_name_typed_in_discord(module, typed, shown, template):
    names = module("names")
    assert names.learn(typed, shown) == template
    assert names.check_template(template) == template


@pytest.mark.parametrize("bad", [None, 5, "", "Members", "{count} {count}", "a\x00{count}", "\u202e{count}",
                                 "\ud800{count}", "x" * 74 + "{count}", "😀" * 37 + "{count}"])
def test_bad_templates(module, bad):
    with pytest.raises(module("errors").StatsError):
        module("names").check_template(bad)


def test_names_always_fit(module):
    names = module("names")
    longest = names.fill("x" * 73 + "{count}", names.show(999_999_999, "comma", "bold"))
    assert names.length(longest) <= 100


def test_goals(module):
    goal = module("stats").next_goal
    assert [goal(n) for n in (0, 9, 10, 99, 100, 999, 1000, 1234, 9999, 10_000, 123_456)] == [
        10, 10, 25, 100, 150, 1000, 1500, 1500, 10_000, 15_000, 150_000]


# ------------------------------------------------------------------ counting

async def test_every_statistic(stats):
    expected = {
        "members": "👥 Members: 1,234", "humans": "🧑 People: 2", "bots": "🤖 Bots: 1", "online": "🟢 Online: 321",
        "voice": "🔊 In voice: 1", "goal": "🎯 Goal: 1,500", "boosts": "🚀 Boosts: 7",
        "boost_level": "💎 Boost level: 2", "channels": "💬 Channels: 2", "text_channels": "📝 Text channels: 1",
        "voice_channels": "🎙️ Voice channels: 1", "roles": "🏷️ Roles: 1", "emojis": "😀 Emojis: 3",
        "stickers": "✨ Stickers: 1",
    }
    for kind, name in expected.items():
        channel, _ = await stats.add(kind)
        assert channel.name == name
    channel, _ = await stats.add("role", role_id=str(stats.vip.id))
    assert channel.name == "🎭 VIP: 1"
    overview = await stats.overview()
    assert {kind["id"] for kind in overview["kinds"]} == {*expected, "role"}
    # The counters do not count themselves.
    assert all(counter["next"] is None and counter["problem"] is None for counter in overview["counters"])
    assert [counter["name"] for counter in overview["counters"]][0] == expected["members"]


async def test_unknown_numbers(stats):
    stats.guild.chunked = False
    assert (await stats.call("POST", "/add", {"kind": "humans"}))[0] == 503
    stats.online = fakes.http_error(discord.HTTPException, 500)
    assert (await stats.call("POST", "/add", {"kind": "online"}))[0] == 503
    assert len(stats.guild.channels) == 2   # No category was made for nothing.
    assert (await stats.add("members"))[0].name == "👥 Members: 1,234"


async def test_online_is_not_asked_all_the_time(stats):
    await stats.add("online")
    await stats.overview()
    await stats.service.update()
    assert stats.fetches == 1


# ------------------------------------------------------------------ creating

async def test_setup_makes_locked_channels(stats):
    status, body = await stats.call("POST", "/setup", {"preset": "members"})
    assert (status, body["created"]) == (200, ["👥 Members: 1,234", "🧑 People: 2", "🤖 Bots: 1"])
    category = next(c for c in stats.guild.channels if isinstance(c, Category))
    assert [type(c) for c in category.channels] == [Voice] * 3
    for channel in (category, *category.channels):
        assert channel.rules[stats.guild.default_role].connect is False
        assert channel.rules[stats.guild.default_role].view_channel is None
        mine = channel.rules[stats.guild.me]
        assert mine.connect and mine.view_channel and mine.manage_channels
    assert (await stats.call("POST", "/setup", {"preset": "members"}))[0] == 409
    # Only what is missing is added, to the same category.
    assert (await stats.call("POST", "/setup", {"preset": "community"}))[1]["created"] == [
        "🟢 Online: 321", "🔊 In voice: 1", "🚀 Boosts: 7"]
    assert len(category.channels) == 6


async def test_a_hidden_category_stays_hidden(stats):
    await stats.add()
    category = next(c for c in stats.guild.channels if isinstance(c, Category))
    category.rules = {
        stats.guild.default_role: discord.PermissionOverwrite(view_channel=False, manage_messages=True),
        stats.vip: discord.PermissionOverwrite(view_channel=True, connect=True),
    }
    channel, _ = await stats.add("bots")
    assert channel.rules[stats.guild.default_role] == discord.PermissionOverwrite(view_channel=False, connect=False)
    assert channel.rules[stats.vip] == discord.PermissionOverwrite(view_channel=True)


async def test_simultaneous_clicks_make_one_channel(stats):
    answers = await asyncio.gather(*(stats.call("POST", "/add", {"kind": "members"}) for _ in range(4)))
    assert sorted(status for status, _ in answers) == [200, 409, 409, 409]
    assert len(stats.guild.channels) == 4


async def test_creating_fails_cleanly(stats):
    stats.guild.me.guild_permissions = discord.Permissions(view_channel=True)
    status, body = await stats.call("POST", "/setup", {"preset": "members"})
    assert status == 403 and "Manage Channels, Connect" in body["message"]
    assert "Manage Channels" in (await stats.overview())["trouble"][0]
    stats.guild.me.guild_permissions = EVERYTHING
    stats.guild.create_error = fakes.forbidden()
    assert (await stats.call("POST", "/add", {"kind": "members"}))[0] == 403
    assert (await stats.overview())["counters"] == []


async def test_most_counters(stats):
    for number in range(20):
        role = stats.guild.role(f"Role {number}")
        await stats.add("role", role_id=str(role.id))
    status, body = await stats.call("POST", "/add", {"kind": "members"})
    assert status == 409 and "at most 20" in body["message"]


@pytest.mark.parametrize(("path", "body"), [
    ("/add", {}), ("/add", {"kind": ["members"]}), ("/add", {"kind": "nope"}), ("/add", {"kind": "role"}),
    ("/add", {"kind": "role", "role_id": "9" * 30}), ("/add", {"kind": "role", "role_id": 5}),
    ("/add", {"kind": "members", "template": 5}), ("/add", {"kind": "members", "template": "Members"}),
    ("/setup", {"preset": "nope"}), ("/setup", {"preset": []}), ("/edit", {"id": True, "template": "{count}"}),
    ("/edit", {"id": "1", "template": "{count}"}), ("/edit", {"id": 2**63, "template": "{count}"}),
    ("/delete", {}), ("/restore", {"id": 0}), ("/add", []),
])
async def test_bad_requests(stats, path, body):
    assert (await stats.call("POST", path, body))[0] == 400
    assert len(stats.guild.channels) == 2


# ------------------------------------------------------------------ updating

async def test_names_follow_the_numbers(stats):
    channel, _ = await stats.add()
    await stats.service.update()
    assert channel.names == []
    stats.guild.member_count = 1240
    assert (await stats.overview())["counters"][0]["next"] == "👥 Members: 1,240"
    assert (await stats.call("POST", "/update"))[0] == 200
    await stats.settle()
    assert channel.names == ["👥 Members: 1,240"]
    overview = await stats.overview()
    assert overview["counters"][0]["next"] is None and overview["updating"] is False
    assert overview["next_minutes"] == 10


async def test_discords_limit_is_never_reached(stats, monkeypatch):
    channel, _ = await stats.add()
    clock = SimpleNamespace(now=5000.0)
    service = importlib.import_module(type(stats.service).__module__)
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: clock.now))
    for count in (1, 2, 3, 4):
        stats.guild.member_count = count
        await stats.service.update()
        clock.now += 60
    assert channel.names == ["👥 Members: 1", "👥 Members: 2"]
    (counter,) = (await stats.overview())["counters"]
    assert counter["next"] == "👥 Members: 4" and counter["wait_minutes"] == 7
    clock.now += 500
    await stats.service.update()
    assert channel.names[-1] == "👥 Members: 4"


async def test_waiting_for_discord_gives_up(stats, monkeypatch):
    channel, _ = await stats.add()
    service = importlib.import_module(type(stats.service).__module__)
    monkeypatch.setattr(service.ask_discord, "__defaults__", (0.01,))
    channel.delay, stats.guild.member_count = 30, 5
    await stats.service.update()
    (counter,) = (await stats.overview())["counters"]
    assert "10 minutes" in counter["problem"] and counter["wait_minutes"] == 11
    assert counter["template"] == "👥 Members: {count}"


async def test_one_failure_does_not_stop_the_others(stats):
    first, _ = await stats.add()
    second, _ = await stats.add("boosts")
    first.error = fakes.http_error(discord.HTTPException, 500)
    stats.guild.member_count, stats.guild.premium_subscription_count = 5, 8
    await stats.service.update()
    assert second.name == "🚀 Boosts: 8"
    assert [bool(c["problem"]) for c in (await stats.overview())["counters"]] == [True, False]
    first.error = None
    await stats.service.update()
    assert first.name == "👥 Members: 5"
    assert not any(c["problem"] for c in (await stats.overview())["counters"])


async def test_missing_permission_is_named(stats):
    channel, _ = await stats.add()
    channel.denied[stats.guild.me.id] = ("connect",)
    stats.guild.member_count = 5
    await stats.service.update()
    assert channel.names == []
    assert "Connect" in (await stats.overview())["counters"][0]["problem"]


async def test_settings_change_the_numbers(stats):
    channel, _ = await stats.add()
    status, _ = await stats.call(
        "PUT", "/settings", {"values": {"number_format": "short", "digits": "bold", "interval": 30}})
    assert status == 200
    await stats.settle()
    assert channel.name == "👥 Members: 𝟏.𝟐K"
    overview = await stats.overview()
    assert overview["interval"] == 30 and overview["next_minutes"] == 30
    (entry,) = await stats.doppler.registry.describe()
    assert entry["settings_schema"] == []


# ------------------------------------------------------- changes in Discord

async def test_renaming_in_discord_changes_the_text(stats):
    channel, _ = await stats.add()
    await channel.rename("🏠 Family of 1,234!")
    await stats.settle()
    assert channel.names == []   # Nothing to correct, so Discord's limit is left alone.
    stats.guild.member_count = 1235
    await stats.service.update()
    assert channel.name == "🏠 Family of 1,235!"
    await channel.rename("Family")
    await stats.settle()
    assert channel.name == "Family: 1,235"
    assert (await stats.overview())["counters"][0]["template"] == "Family: {count}"


async def test_renaming_while_the_bot_is_off(stats):
    channel, _ = await stats.add()
    await stats.doppler.registry.unload("serverstats")
    channel.name, stats.guild.member_count = "Humans 1,234", 2000
    await stats.doppler.registry.load("serverstats")
    await stats.settle()
    assert channel.name == "Humans 2,000"


async def test_late_events_do_not_undo_an_edit(stats):
    """Until Discord's event arrives, the cached channel still has its old name."""
    channel, counter_id = await stats.add()
    stats.guild.late = True
    status, body = await stats.call("POST", "/edit", {"id": counter_id, "template": "People: {count}"})
    assert (status, body["message"]) == (200, "Saved.")
    await stats.service.update()
    (counter,) = (await stats.overview())["counters"]
    assert (counter["template"], counter["name"], counter["next"]) == ("People: {count}", "People: 1,234", None)
    assert channel.names == ["People: 1,234"]
    await channel.rename("People: 1,234")
    await stats.settle()
    assert (await stats.overview())["counters"][0]["template"] == "People: {count}"


async def test_an_edit_that_has_to_wait(stats):
    channel, counter_id = await stats.add()
    for template in ("A {count}", "B {count}"):
        await stats.call("POST", "/edit", {"id": counter_id, "template": template})
    _, body = await stats.call("POST", "/edit", {"id": counter_id, "template": "C {count}"})
    assert "11 minutes" in body["message"]
    await stats.service.update()
    (counter,) = (await stats.overview())["counters"]
    assert (counter["template"], counter["name"], counter["next"]) == ("C {count}", "B 1,234", "C 1,234")
    await channel.rename("D 1,234 d")   # While that one is still waiting.
    await stats.settle()
    assert (await stats.overview())["counters"][0]["template"] == "D {count} d"


async def test_a_name_that_discord_changes(stats):
    channel, counter_id = await stats.add()

    async def edit(*, name, reason):
        channel.names.append(name)
        await channel.rename(name.replace("bad", "***"))
        return SimpleNamespace(name=channel.name)

    channel.edit = edit
    await stats.call("POST", "/edit", {"id": counter_id, "template": "bad {count}"})
    await stats.settle()
    await stats.service.update()
    assert channel.names == ["bad 1,234"]


async def test_deleting_in_discord(stats):
    channel, _ = await stats.add()
    await channel.delete()
    await stats.settle()
    assert (await stats.overview())["counters"] == []
    await stats.add()


async def test_restoring_a_channel(stats):
    channel, counter_id = await stats.add(template="Us {count}")
    assert (await stats.call("POST", "/restore", {"id": counter_id}))[0] == 409
    stats.guild.channels.remove(channel)   # Deleted while the bot was off.
    await stats.service.update()
    (counter,) = (await stats.overview())["counters"]
    assert counter["missing"] and "deleted" in counter["problem"]
    assert (await stats.call("POST", "/restore", {"id": counter_id}))[1] == {"name": "Us 1,234"}
    (counter,) = (await stats.overview())["counters"]
    assert not counter["missing"] and counter["problem"] is None
    assert stats.guild.channels[-1].name == "Us 1,234"


async def test_a_deleted_role(stats):
    channel, _ = await stats.add("role", role_id=str(stats.vip.id))
    stats.guild.roles.remove(stats.vip)
    await stats.service.update()
    assert channel.names == []
    assert "role was deleted" in (await stats.overview())["counters"][0]["problem"]


# ------------------------------------------------------------------ deleting

async def test_deleting(stats):
    channel, counter_id = await stats.add()
    channel.error = fakes.forbidden()
    assert (await stats.call("POST", "/delete", {"id": counter_id}))[0] == 403
    assert len((await stats.overview())["counters"]) == 1
    channel.error = None
    assert (await stats.call("POST", "/delete", {"id": counter_id}))[0] == 200
    assert channel not in stats.guild.channels
    assert (await stats.call("POST", "/delete", {"id": counter_id}))[0] == 404


@pytest.mark.parametrize("shared", [False, True])
async def test_deleting_everything(stats, shared):
    await stats.call("POST", "/setup", {"preset": "members"})
    category = next(c for c in stats.guild.channels if isinstance(c, Category))
    if shared:
        stats.guild.make(Voice, "Somebody's", category)
    assert (await stats.call("POST", "/delete-all"))[1] == {"deleted": 3}
    assert [c.name for c in stats.guild.channels] == [
        "general", "Lounge", *([category.name, "Somebody's"] if shared else [])]


# ------------------------------------------------------- commands, lifecycle

async def test_commands(stats):
    assert "👥 Members: 1,234, 🧑 People: 2" in await stats.command("setup", "members")
    assert "already" in await stats.command("setup", "members")
    assert await stats.command("add", "boosts", None, "Nitro") == "✅ Created Nitro: 7."
    assert "Choose the role" in await stats.command("add", "role")
    assert "VIP: 1" in await stats.command("add", "role", stats.vip)
    status = await stats.command("status")
    assert "**Nitro: 7** – Boosts" in status and "every 10 minutes" in status
    nitro = next(c for c in stats.guild.channels if c.name == "Nitro: 7")
    assert await stats.command("remove", nitro) == "✅ Deleted Nitro: 7."
    assert "not a counter" in await stats.command("remove", stats.lounge)
    assert "deletes 4 counters" in await stats.command("remove-all")
    assert await stats.command("remove-all", True) == "✅ Deleted 4 counters."
    assert "no counters yet" in await stats.command("status")


async def test_commands_need_manage_channels(stats):
    kim = stats.guild.members[1]
    for name, *args in (("setup", "members"), ("add", "members"), ("remove", stats.lounge), ("remove-all", True),
                        ("status",)):
        assert "You need Manage Channels" in await stats.command(name, *args, user=kim)
    assert len(stats.guild.channels) == 2


async def test_without_a_connection(stats):
    stats.bot.online.clear()
    assert (await stats.overview())["connected"] is False
    for path, body in (("/add", {"kind": "members"}), ("/setup", {"preset": "members"}), ("/update", {}),
                       ("/delete-all", {})):
        assert (await stats.call("POST", path, body))[0] == 503
    assert (await stats.call("PUT", "/settings", {"values": {"interval": 20}}))[0] == 200
    assert "not connected" in await stats.command("status")


async def test_start_before_login_and_reload(doppler, http):
    harness = Harness(doppler, http)
    doppler.bot.online.clear()
    doppler.install(ROOT / "serverstats")
    assert await doppler.registry.load("serverstats"), doppler.registry.errors
    doppler.bot.online.set()
    await harness.settle()
    channel, _ = await harness.add()
    service = harness.service
    assert await doppler.registry.unload("serverstats")
    assert [task for task in asyncio.all_tasks() if task.get_name().startswith("serverstats")] == []
    with pytest.raises(Exception, match="restarting"):
        await service.add("boosts", 0, None, "test")
    harness.guild.member_count = 99
    assert await doppler.registry.load("serverstats")
    await harness.settle()
    assert channel.name == "👥 Members: 99"


async def test_untrusted_source(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "serverstats")
    doppler.set_trusted(False)
    assert await doppler.registry.load("serverstats"), doppler.registry.errors
    assert (await harness.call("GET", "/overview"))[0] == 404
    assert "Created" in await harness.command("setup", "growth")
    (entry,) = await doppler.registry.describe()
    assert [field["key"] for field in entry["settings_schema"]] == ["interval", "number_format", "digits"]


async def test_fixture_matches_the_answers(stats):
    """The preview shows what the plugin really sends."""
    await stats.call("POST", "/setup", {"preset": "members"})
    real = await stats.overview()
    sample = json.loads((ROOT / "tests/fixtures/serverstats.json").read_text())["endpoints"]["GET /overview"]
    assert sample.keys() == real.keys()
    for key in ("counters", "kinds", "roles", "presets"):
        assert sample[key][0].keys() == real[key][0].keys()
    assert [{**kind, "shown": None} for kind in sample["kinds"]] == [{**kind, "shown": None} for kind in real["kinds"]]
    assert sample["presets"] == real["presets"] and sample["limits"] == real["limits"]
