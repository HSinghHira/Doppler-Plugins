"""Temp Voice Channels: creating, controlling and deleting, the panel, commands and the page's endpoints."""

import asyncio
import importlib
import json
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

ENTER = ("view_channel", "connect")
BOT = discord.Permissions(
    view_channel=True, connect=True, manage_channels=True, manage_roles=True, move_members=True, send_messages=True,
    embed_links=True, read_message_history=True, speak=True, set_voice_channel_status=True,
)


def rule(**values):
    return discord.PermissionOverwrite(**values)


class _Channel:
    category = property(lambda self: self.guild.get_channel(self.category_id))
    category_id = None
    overwrites = property(lambda self: self.rules)
    position = 3

    def __init__(self, guild, name, category=None, rules=None):
        self.guild, self.id, self.name = guild, fakes.next_id(), name
        self.category_id = category.id if category else None
        self.rules, self.error = dict(rules or {}), None

    def permissions_for(self, who):
        """Discord's rules, calculated by discord.py itself."""
        value = who._permissions if isinstance(who, discord.Role) else who.guild_permissions.value
        permissions = discord.Permissions(value)
        if permissions.administrator:
            return discord.Permissions.all()
        pairs = {target.id: overwrite.pair() for target, overwrite in self.rules.items()}
        levels = [[self.guild.id], [r.id for r in getattr(who, "roles", ()) if not r.is_default()], [who.id]]
        for level in levels:
            found = [pairs[i] for i in level if i in pairs]
            allow = deny = 0
            for a, d in found:
                allow, deny = allow | a.value, deny | d.value
            permissions.handle_overwrite(allow, deny)
        return permissions

    async def delete(self, *, reason=None):
        await asyncio.sleep(0)
        if self.error:
            raise self.error
        self.guild.channels.remove(self)
        for member in list(getattr(self, "members", ())):
            self.guild.put(member, None)
        self.guild.bot.dispatch("guild_channel_delete", self)


class Voice(_Channel, fakes._Sends, discord.VoiceChannel):
    get_partial_message = fakes.TextChannel.get_partial_message
    members = property(lambda self: [m for m in self.guild.members if m.voice and m.voice.channel is self])

    def __init__(self, guild, name, category=None, rules=None):
        super().__init__(guild, name, category, rules)
        self.messages, self.send_error, self.user_limit, self.bitrate, self.status = [], None, 0, 64000, None
        self.edits = []

    async def send(self, content=None, *, embed=None, view=None, allowed_mentions=None, delete_after=None):
        assert allowed_mentions is not None
        return await super().send(content, embed=embed, view=view, allowed_mentions=allowed_mentions)

    async def edit(self, *, reason, **changes):
        await asyncio.sleep(0)
        if self.error:
            raise self.error
        self.edits.append(changes)
        self.rules = changes.pop("overwrites", self.rules)
        for key, value in changes.items():
            setattr(self, key, value)
        self.guild.bot.dispatch("guild_channel_update", self, self)
        return self


class Category(_Channel, discord.CategoryChannel):
    channels = property(lambda self: [c for c in self.guild.channels if getattr(c, "category_id", None) == self.id])


class Member(fakes.Member):
    voice = None
    move_error = None

    async def move_to(self, channel, *, reason=None):
        await asyncio.sleep(0)
        if self.move_error:
            raise self.move_error
        if self.voice is None:
            raise fakes.http_error(discord.HTTPException, 400, 40032)
        self.guild.put(self, channel)


class Server(fakes.Guild):
    unavailable = False
    afk_channel = None
    bitrate_limit = 96000.0
    create_error = None
    delay = 0

    def put(self, member, channel):
        """Move somebody, and tell the bot about it afterwards, as Discord does."""
        before = SimpleNamespace(channel=member.voice and member.voice.channel)
        member.voice = SimpleNamespace(channel=channel) if channel else None
        self.bot.dispatch("voice_state_update", member, before, SimpleNamespace(channel=channel))

    def make(self, kind, name, category=None, rules=None):
        self.channels.append(kind(self, name, category, rules))
        return self.channels[-1]

    async def create_voice_channel(self, name, *, category, overwrites, reason, position=0, **options):
        await asyncio.sleep(self.delay)
        if self.create_error:
            raise self.create_error
        bits = self.me.guild_permissions.value
        for overwrite in overwrites.values():   # Discord refuses what the bot does not have itself.
            for side in overwrite.pair():
                assert not side.value & ~bits and not side.manage_roles
        channel = self.make(Voice, name, category, overwrites)
        for key, value in options.items():
            setattr(channel, key, value)
        return channel

    async def create_category(self, name, *, reason):
        return self.make(Category, name)


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.guild.__class__ = Server
        self.bot.loop = asyncio.get_running_loop()      # Events need it, and only logging in would set it.
        everybody = discord.Permissions(view_channel=True, connect=True, speak=True)
        self.guild.everyone._permissions = everybody.value
        self.guild.me.guild_permissions = BOT
        self.guild.me.bot = True
        self.category = self.guild.make(Category, "Voice")
        self.hub = self.guild.make(Voice, "Join to create", self.category)
        self.lounge = self.guild.make(Voice, "Lounge", self.category)
        self.guild.members = []
        self.ann, self.bo, self.cy = (self.member(name) for name in ("Ann", "Bo", "Cy"))
        self.staff = self.member("Sam", manage_channels=True, manage_guild=True)

    plugin = property(lambda self: self.doppler.registry.loaded["tempvoice"].instance)
    service = property(lambda self: self.plugin.service)
    rooms = property(lambda self: self.service.rooms)

    def member(self, name, roles=(), **permissions):
        member = Member(self.guild, name, [self.guild.everyone, *roles])
        member.guild_permissions = discord.Permissions(
            self.guild.everyone._permissions | discord.Permissions(**permissions).value)
        self.guild.members.append(member)
        return member

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def settle(self, rounds=60):
        for _ in range(rounds):
            await asyncio.sleep(0.001)

    async def join(self, member, channel=None):
        self.guild.put(member, channel or self.hub)
        await self.settle()

    async def leave(self, member):
        self.guild.put(member, None)
        await self.settle()

    async def create(self, member):
        await self.join(member)
        room = self.service.owned_by(member.id)
        assert room, self.hub.messages and self.hub.messages[-1].content
        return self.guild.get_channel(room.channel_id)

    def can(self, member, channel):
        permissions = channel.permissions_for(member)
        return permissions.view_channel, permissions.connect

    async def press(self, name, member, channel):
        """Press a button of the panel the way discord.py routes it, by custom id."""
        interaction = fakes.Interaction(member, channel, channel.messages[0])
        views = self.bot._connection._view_store._views
        key = (discord.ComponentType.button.value, f"tempvoice:{name}")
        assert key not in views.get(interaction.message.id, {}), "the message listens by itself"
        item = views[None][key]
        return await self.run(item.view, item, interaction)

    async def run(self, view, item, interaction):
        try:
            await item.callback(interaction)
        except Exception as error:
            await view.on_error(interaction, error, item)
        await self.settle(5)
        return interaction

    async def choose(self, name, member, channel, target):
        menu = (await self.press(name, member, channel)).view
        menu.choose._values = [target]
        return await self.run(menu, menu.choose, fakes.Interaction(member, channel))

    async def submit(self, name, member, channel, text):
        form = (await self.press(name, member, channel)).modal
        form.text._value = text
        interaction = fakes.Interaction(member, channel)
        try:
            await form.on_submit(interaction)
        except Exception as error:
            await form.on_error(interaction, error)
        return interaction

    async def command(self, name, user, /, in_channel=None, **arguments):
        cog = next(iter(self.bot.cogs.values()))
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user, in_channel or self.lounge)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        await self.settle(5)
        return interaction

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/tempvoice{path}", **options) as response:
            return response.status, await response.json()


@pytest.fixture
async def tv(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "tempvoice")
    assert await doppler.registry.load("tempvoice"), doppler.registry.errors
    await harness.set(empty_seconds=0, cooldown=0)
    await harness.service.save_hub(harness.hub.id)
    await harness.settle()
    return harness


@pytest.fixture
def module(tv):
    package = type(tv.plugin).__module__.rpartition(".")[0]
    return lambda name: importlib.import_module(f"{package}.{name}")


@pytest.fixture
def clock(tv, module, monkeypatch):
    clock = SimpleNamespace(now=1_800_000_000, real=module("service").time)
    monkeypatch.setattr(module("service"), "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now))
    return clock


# --------------------------------------------------------------------- names

def test_names(module):
    names = module("names")
    words = names.forbidden_words("bad, *evil*\n** , ,x(y")
    assert names.allowed("badge of honour", words) and names.allowed("fine", words)
    for text in ("BAD luck", "ｂａｄ", "the devils", "x(y", "discord.gg/abc", "https://a.b", "discord . com/invite"):
        assert not names.allowed(text, words), text
    assert names.tidy(" a\u202eb\u200b \n c 👨\u200d👩 ") == "ab c 👨\u200d👩"
    assert names.compose("{user}'s {number}", "{number}", 4, words) == "{number}'s 4"
    assert names.compose("{user} room", "bad", 1, words) == "Voice room"
    assert names.compose("{user}", "\u200b", 7, words) == "Voice"
    long = names.compose("{user} & {user} #{number}", "x" * 200, 12, words)
    assert len(long) <= 100 and long.endswith("#12")


# ------------------------------------------------------------------ creating

async def test_create_and_delete(tv):
    channel = await tv.create(tv.ann)
    assert channel.name == "Ann's channel" and channel.category is tv.category and tv.ann.voice.channel is channel
    assert channel.messages[0].content == tv.ann.mention and channel.messages[0].allowed_mentions.users is True
    assert await tv.service.store.created() == 1

    await tv.join(tv.bo, channel)
    await tv.leave(tv.ann)
    assert channel in tv.guild.channels
    robot = tv.member("Robot")
    robot.bot = True
    await tv.join(robot, channel)
    await tv.leave(tv.bo)
    assert channel not in tv.guild.channels and not tv.rooms and await tv.service.store.rooms() == []
    assert not tv.service._timers and not tv.service._locks


async def test_empty_channels_wait(tv, clock):
    await tv.set(empty_seconds=60)
    channel = await tv.create(tv.ann)
    await tv.leave(tv.ann)
    await tv.join(tv.ann, channel)
    assert tv.rooms[channel.id].empty_since == 0
    await tv.leave(tv.ann)
    clock.now += 59
    await tv.service.check(channel.id)
    assert channel in tv.guild.channels and channel.id in tv.service._timers
    clock.now += 1
    await tv.service.check(channel.id)
    assert channel not in tv.guild.channels


async def test_many_at_once_get_numbers(tv):
    await tv.service.save_hub(tv.hub.id, name="Room {number}")
    for member in (tv.ann, tv.bo, tv.cy):
        tv.guild.put(member, tv.hub)
    await tv.settle()
    assert sorted(tv.guild.get_channel(r).name for r in tv.rooms) == ["Room 1", "Room 2", "Room 3"]
    await tv.leave(next(m for m in (tv.ann, tv.bo, tv.cy) if m.voice.channel.name == "Room 2"))
    await tv.join(tv.staff)
    assert tv.staff.voice.channel.name == "Room 2"


async def test_owner_goes_back_to_their_channel(tv):
    channel = await tv.create(tv.ann)
    await tv.join(tv.bo, channel)
    await tv.join(tv.ann)
    assert tv.ann.voice.channel is channel and len(tv.rooms) == 1


async def test_member_who_left_early_leaves_nothing_behind(tv):
    tv.guild.delay = 0.02
    tv.guild.put(tv.ann, tv.hub)
    await tv.settle(5)
    tv.guild.put(tv.ann, tv.lounge)
    await tv.settle()
    assert not tv.rooms and len(tv.guild.channels) == 3 and tv.ann.voice.channel is tv.lounge

    tv.guild.delay, tv.ann.move_error = 0, fakes.http_error(discord.HTTPException, 400, 40032)
    await tv.join(tv.ann)
    assert not tv.rooms and len(tv.guild.channels) == 3


async def test_who_may_create(tv, clock):
    vip, naughty = tv.guild.role("VIP"), tv.guild.role("Naughty")
    await tv.service.save_hub(tv.hub.id, role_id=vip.id, most=1)
    await tv.set(denied_role_id=naughty.id, cooldown=60)
    await tv.join(tv.ann)
    assert tv.ann.voice is None and "need the role **VIP**" in tv.hub.messages[-1].content
    tv.ann.roles.append(vip)
    tv.bo.roles += [vip, naughty]
    await tv.join(tv.bo)
    assert "may not create" in tv.hub.messages[-1].content
    await tv.create(tv.ann)
    tv.cy.roles.append(vip)
    await tv.join(tv.cy)
    assert "taken" in tv.hub.messages[-1].content
    await tv.leave(tv.ann)
    await tv.join(tv.ann)
    assert "Try again in 1 min" in tv.hub.messages[-1].content
    clock.now += 61
    await tv.create(tv.ann)


@pytest.mark.parametrize("lacking", ["manage_channels", "manage_roles", "move_members", "connect", "embed_links"])
async def test_missing_permissions_are_named(tv, lacking):
    permissions = discord.Permissions(BOT.value)
    permissions.update(**{lacking: False})
    tv.guild.me.guild_permissions = permissions
    # A rule in the category does not help: Discord wants the permission in the bot's role.
    tv.category.rules[tv.guild.me] = rule(**{lacking: True})
    await tv.join(tv.ann)
    label = lacking.replace("_", " ").title()
    assert not tv.rooms and label in tv.hub.messages[-1].content and label in tv.service.failure
    hub = (await tv.call("GET", "/overview"))[1]["hubs"][0]
    assert any(label in problem for problem in hub["problems"])


async def test_discords_refusals(tv):
    tv.guild.create_error = fakes.forbidden()
    await tv.join(tv.ann)
    assert "does not allow" in tv.hub.messages[-1].content and not tv.rooms
    tv.guild.create_error = None
    channel = await tv.create(tv.ann)
    assert tv.service.failure is None
    channel.error = fakes.forbidden()
    await tv.leave(tv.ann)
    assert channel.id in tv.rooms and channel.id in tv.service._timers and "deleted" in tv.service.failure
    channel.error = None
    await tv.service.check(channel.id)
    assert not tv.rooms


# ---------------------------------------------------------------- permissions

async def test_private_areas_stay_private(tv, module):
    """Unlocking, showing or allowing never opens a channel to somebody the creator channel keeps out."""
    member_role, muted = tv.guild.role("Member"), tv.guild.role("Muted")
    tv.hub.rules = {
        tv.guild.everyone: rule(view_channel=False, connect=False), member_role: rule(view_channel=True, connect=True),
        muted: rule(speak=False, priority_speaker=False), tv.guild.me: rule(view_channel=True, connect=True),
    }
    tv.ann.roles.append(member_role)
    tv.bo.roles.append(member_role)
    channel = await tv.create(tv.ann)
    assert tv.can(tv.bo, channel) == (True, True) and tv.can(tv.cy, channel) == (False, False)
    assert channel.rules[muted].speak is False and channel.rules[muted].priority_speaker is None
    problems = (await tv.call("GET", "/overview"))[1]["hubs"][0]["problems"]
    assert problems == ["New channels will not copy these permissions, because the bot does not have them itself: "
                        "Priority Speaker."]

    await tv.press("lock", tv.ann, channel)
    assert tv.can(tv.bo, channel) == (True, False) and tv.can(tv.guild.me, channel) == (True, True)
    await tv.press("hide", tv.ann, channel)
    assert tv.can(tv.bo, channel) == (False, False) and tv.can(tv.ann, channel) == (True, True)
    answer = await tv.choose("allow", tv.ann, channel, tv.cy)
    assert "no access to this part" in answer.last and tv.can(tv.cy, channel) == (False, False)
    await tv.choose("allow", tv.ann, channel, tv.bo)
    assert tv.can(tv.bo, channel) == (True, True)
    await tv.press("lock", tv.ann, channel)
    await tv.press("hide", tv.ann, channel)
    await tv.choose("reset", tv.ann, channel, tv.bo)
    assert tv.can(tv.bo, channel) == (True, True) and tv.can(tv.cy, channel) == (False, False)


def test_own_calculation_matches_discords(tv, module):
    access = module("access")
    role = tv.guild.role("R")
    tv.bo.roles.append(role)
    options = [None, True, False]
    for everyone in options:
        for by_role in options:
            for own in options:
                tv.hub.rules = {tv.guild.everyone: rule(connect=everyone), role: rule(connect=by_role),
                                tv.bo: rule(connect=own)}
                expected = tv.hub.permissions_for(tv.bo).connect
                assert access.member_can_enter(tv.bo, access.rules_of(tv.hub)) is expected
    admin = tv.member("Root", administrator=True)
    assert access.member_can_enter(admin, access.rules_of(tv.hub))


async def test_permissions_from_the_category(tv):
    tv.hub.rules = {tv.guild.everyone: rule(speak=False)}
    tv.category.rules = {tv.guild.everyone: rule(view_channel=False), tv.bo: rule(view_channel=True),
                         tv.guild.me: rule(view_channel=True)}
    assert "cannot speak" in (await tv.call("GET", "/overview"))[1]["hubs"][0]["problems"][0]
    await tv.service.save_hub(tv.hub.id, source="category")
    channel = await tv.create(tv.ann)
    assert channel.rules[tv.guild.everyone].speak is None and tv.can(tv.bo, channel)[0]
    assert not tv.can(tv.cy, channel)[0]


async def test_staff_role(tv):
    helper = tv.guild.role("Helper")
    tv.bo.roles.append(helper)
    await tv.set(staff_role_id=helper.id)
    await tv.service.save_hub(tv.hub.id, locked=True, hidden=True)
    channel = await tv.create(tv.ann)
    assert tv.can(tv.bo, channel) == (True, True) and tv.can(tv.cy, channel) == (False, False)
    assert "Staff cannot" in (await tv.choose("block", tv.ann, channel, tv.bo)).last
    assert "unlocked" in (await tv.press("lock", tv.bo, channel)).last
    # @everyone can be chosen in Doppler's own form. It must not make everybody staff.
    await tv.set(staff_role_id=tv.guild.id)
    assert not await tv.service.is_staff(tv.cy)


async def test_verifier_warning(tv):
    tv.doppler.registry.manifests["verifier"] = object()
    try:
        assert "not verified" in (await tv.call("GET", "/overview"))[1]["hubs"][0]["problems"][0]
        tv.hub.rules = {tv.guild.everyone: rule(connect=False)}
        assert (await tv.call("GET", "/overview"))[1]["hubs"][0]["problems"] == []
    finally:
        del tv.doppler.registry.manifests["verifier"]


async def test_official_plugin_warning(tv):
    tv.doppler.registry.loaded["voice"] = object()
    try:
        assert "running, too" in (await tv.call("GET", "/overview"))[1]["notes"][0]
    finally:
        del tv.doppler.registry.loaded["voice"]


# ------------------------------------------------------------------- control

async def test_panel_buttons(tv):
    channel = await tv.create(tv.ann)
    await tv.join(tv.bo, channel)
    panel = channel.messages[0]
    assert panel.buttons[3:5] == ["Lock", "Hide"]
    assert "Only the channel's owner" in (await tv.press("lock", tv.bo, channel)).last
    for button in ("name", "allow", "delete"):
        answer = await tv.press(button, tv.bo, channel)
        assert "Only the channel's owner" in answer.last and answer.modal is None and answer.view is None
    await tv.press("lock", tv.ann, channel)
    assert panel.buttons[3] == "Unlock" and "Locked" in panel.embed.fields[0].value
    assert tv.can(tv.bo, channel)[1], "who is inside may come back"
    assert not tv.can(tv.cy, channel)[1]
    await tv.press("lock", tv.ann, channel)
    assert tv.rooms[channel.id].guests == () and tv.can(tv.cy, channel)[1]

    await tv.submit("limit", tv.ann, channel, "5")
    assert channel.user_limit == 5 and panel.embed.fields[1].value == "5"
    assert "whole number" in (await tv.submit("limit", tv.ann, channel, "x")).last
    await tv.submit("status", tv.ann, channel, "Playing chess")
    assert channel.status == "Playing chess"
    await tv.submit("status", tv.ann, channel, "")
    assert channel.status is None
    menu = (await tv.press("quality", tv.ann, channel)).view
    assert [option.value for option in menu.choose.options] == ["8", "32", "64", "96"]
    menu.choose._values = ["32"]
    await tv.run(menu, menu.choose, fakes.Interaction(tv.ann, channel))
    assert channel.bitrate == 32000 and panel.embed.fields[2].value == "32 kbps"
    assert "8 to 96" in (await tv.command("voice quality", tv.ann, kbps=128)).last
    # Staff change the limit in Discord itself.
    await channel.edit(user_limit=9, reason="staff")
    await tv.settle()
    assert panel.embed.fields[1].value == "9"
    await tv.leave(tv.bo)
    await tv.leave(tv.ann)
    assert (await tv.create(tv.ann)).bitrate == 32000


async def test_renaming(tv, clock):
    await tv.set(words="bad")
    channel = await tv.create(tv.ann)
    assert "not allowed" in (await tv.submit("name", tv.ann, channel, "bad room")).last
    assert "not allowed" in (await tv.command("voice name", tv.ann, name="discord.gg/x")).last
    assert "**Chess**" in (await tv.submit("name", tv.ann, channel, " Chess ")).last
    await tv.command("voice name", tv.ann, name="Go")
    assert "Try again in 10 min" in (await tv.command("voice name", tv.ann, name="Poker")).last
    assert channel.name == "Go"
    clock.now += 601
    await tv.command("voice name", tv.ann, name="Poker")
    assert channel.name == "Poker"


async def test_block_kick_and_reset(tv):
    channel = await tv.create(tv.ann)
    await tv.join(tv.bo, channel)
    await tv.press("lock", tv.ann, channel)
    await tv.choose("kick", tv.ann, channel, tv.bo)
    assert tv.bo.voice is None and not tv.can(tv.bo, channel)[1]
    assert "is not in the channel" in (await tv.choose("kick", tv.ann, channel, tv.bo)).last
    await tv.press("lock", tv.ann, channel)

    await tv.join(tv.bo, channel)
    await tv.choose("block", tv.ann, channel, tv.bo)
    assert tv.bo.voice is None and tv.can(tv.bo, channel) == (False, False)
    assert "Blocked" in [field.name for field in channel.messages[0].embed.fields]
    for target in (tv.ann, tv.guild.me, tv.staff):
        assert (await tv.choose("block", tv.ann, channel, target)).last.startswith("❌")
    # Discord forgets the rule when a member leaves the server.
    channel.rules = {target: value for target, value in channel.rules.items() if target is not tv.bo}
    tv.bot.dispatch("member_join", tv.bo)
    await tv.settle()
    assert tv.can(tv.bo, channel) == (False, False)
    await tv.choose("reset", tv.ann, channel, tv.bo)
    assert tv.can(tv.bo, channel) == (True, True)
    assert "neither" in (await tv.choose("reset", tv.ann, channel, tv.bo)).last
    stranger = SimpleNamespace(id=5, display_name="Gone")
    assert "not on this server" in (await tv.choose("allow", tv.ann, channel, stranger)).last


async def test_transfer_and_claim(tv, clock):
    channel = await tv.create(tv.ann)
    await tv.join(tv.bo, channel)
    assert "has to be in" in (await tv.choose("transfer", tv.ann, channel, tv.cy)).last
    assert "still here" in (await tv.press("claim", tv.bo, channel)).last
    await tv.press("lock", tv.ann, channel)
    await tv.choose("transfer", tv.ann, channel, tv.bo)
    assert tv.rooms[channel.id].owner_id == tv.bo.id and tv.can(tv.ann, channel)[1]
    assert "Only the channel's owner" in (await tv.press("lock", tv.ann, channel)).last

    await tv.leave(tv.bo)
    assert "has to be in" in (await tv.press("claim", tv.cy, channel)).last
    assert "Try again in 5 min" in (await tv.press("claim", tv.ann, channel)).last
    clock.now += 300
    assert "yours now" in (await tv.press("claim", tv.ann, channel)).last
    await tv.set(owner_gone="keep")
    await tv.join(tv.bo, channel)
    await tv.leave(tv.ann)
    clock.now += 9999
    assert "stay with their owner" in (await tv.press("claim", tv.bo, channel)).last


async def test_channel_passes_on(tv, clock):
    await tv.set(owner_gone="pass", owner_gone_minutes=2)
    channel = await tv.create(tv.ann)
    await tv.join(tv.cy, channel)
    await tv.join(tv.bo, channel)
    await tv.leave(tv.ann)
    await tv.join(tv.ann, channel)
    assert tv.rooms[channel.id].owner_left_at == 0
    await tv.leave(tv.ann)
    clock.now += 119
    await tv.service.check(channel.id)
    assert tv.rooms[channel.id].owner_id == tv.ann.id
    clock.now += 1
    await tv.service.check(channel.id)
    assert tv.rooms[channel.id].owner_id == tv.cy.id
    assert tv.cy.mention in channel.messages[-1].content


async def test_choices_are_remembered(tv):
    channel = await tv.create(tv.ann)
    await tv.submit("name", tv.ann, channel, "Chess club")
    await tv.submit("limit", tv.ann, channel, "4")
    await tv.press("lock", tv.ann, channel)
    await tv.choose("allow", tv.ann, channel, tv.cy)
    await tv.choose("block", tv.ann, channel, tv.bo)
    await tv.press("hide", tv.staff, channel)   # Staff's choice, not hers.
    await tv.leave(tv.ann)
    await tv.set(words="chess")
    channel = await tv.create(tv.ann)
    assert channel.name == "Ann's channel" and channel.user_limit == 4
    await tv.leave(tv.ann)
    await tv.set(words="")
    channel = await tv.create(tv.ann)
    room = tv.rooms[channel.id]
    assert channel.name == "Chess club" and room.locked and not room.hidden
    assert tv.can(tv.cy, channel) == (True, True) and tv.can(tv.bo, channel) == (False, False)
    await tv.leave(tv.ann)

    # Cy is no longer let into this part of the server.
    tv.hub.rules = {tv.cy: rule(view_channel=False)}
    channel = await tv.create(tv.ann)
    assert tv.rooms[channel.id].allowed == () and not tv.can(tv.cy, channel)[0]
    await tv.leave(tv.ann)
    assert "fresh" in (await tv.command("voice forget", tv.ann)).last
    assert (await tv.create(tv.ann)).name == "Ann's channel"


async def test_lists_have_a_limit(tv, module, monkeypatch):
    monkeypatch.setattr(module("service"), "MAX_PEOPLE", 1)
    channel = await tv.create(tv.ann)
    await tv.choose("block", tv.ann, channel, tv.bo)
    assert "at most 1" in (await tv.choose("block", tv.ann, channel, tv.cy)).last


async def test_slow_discord(tv, module, monkeypatch):
    channel = await tv.create(tv.ann)
    monkeypatch.setattr(module("service"), "PATIENCE", 0.01)

    async def forever(**changes):
        await asyncio.sleep(60)

    channel.edit = forever
    assert "too long" in (await tv.press("lock", tv.ann, channel)).last
    assert not tv.rooms[channel.id].locked


async def test_deleting(tv):
    log = tv.guild.channel("log")
    await tv.set(log_channel_id=log.id)
    channel = await tv.create(tv.ann)
    asked = await tv.press("delete", tv.ann, channel)
    await tv.run(asked.view, asked.view.cancel, fakes.Interaction(tv.ann, channel))
    assert channel in tv.guild.channels
    asked = await tv.command("voice delete", tv.ann)
    await tv.run(asked.view, asked.view.confirm, fakes.Interaction(tv.ann, channel))
    assert channel not in tv.guild.channels and not tv.rooms and tv.ann.voice is None
    assert [m.content for m in log.messages] == [
        "🎙️ **Ann** created **Ann's channel**.", "🗑️ **Ann's channel** was deleted by Ann."]

    channel = await tv.create(tv.ann)
    await channel.delete()      # By hand, in Discord.
    await tv.settle()
    assert not tv.rooms


# ------------------------------------------------------------------ commands

async def test_commands_find_the_channel(tv):
    assert "Join a temporary" in (await tv.command("voice lock", tv.ann)).last
    channel = await tv.create(tv.ann)
    await tv.join(tv.bo, channel)
    await tv.join(tv.ann, tv.lounge)
    await tv.command("voice lock", tv.ann)
    assert tv.rooms[channel.id].locked
    await tv.command("voice lock", tv.ann)
    assert tv.rooms[channel.id].locked, "the command does not toggle"
    assert "Only the channel's owner" in (await tv.command("voice unlock", tv.bo)).last
    for name in ("unlock", "hide", "show"):
        await tv.command(f"voice {name}", tv.ann)
    for name in ("block", "reset", "allow"):
        assert (await tv.command(f"voice {name}", tv.ann, member=tv.cy)).last[0] in "🚫↩✅"
    await tv.command("voice limit", tv.ann, people=3)
    assert channel.user_limit == 3
    old = channel.messages[0]
    await tv.command("voice panel", tv.ann)
    assert old not in channel.messages and tv.rooms[channel.id].panel_id == channel.messages[-1].id
    assert (await tv.command("voice info", tv.bo)).answers


async def test_admin_commands(tv):
    for name, arguments in (("setup", {}), ("add", {"channel": tv.lounge}), ("remove", {"channel": tv.hub}),
                            ("list", {})):
        assert "Manage Server" in (await tv.command(f"voice-admin {name}", tv.ann, **arguments)).last
    assert "✅" in (await tv.command("voice-admin add", tv.staff, channel=tv.lounge, name="G {number}", limit=2)).last
    await tv.command("voice-admin add", tv.staff, channel=tv.lounge, limit=3)
    hub = tv.service.hubs[tv.lounge.id]
    assert (hub.name, hub.user_limit) == ("G {number}", 3)
    await tv.command("voice-admin remove", tv.staff, channel=tv.lounge)
    assert "does not exist" in (await tv.command("voice-admin remove", tv.staff, channel=tv.lounge)).last
    await tv.command("voice-admin setup", tv.staff)
    made = tv.guild.channels[-1]
    assert made.name == "➕ Create a channel" and made.category.name == "Voice channels" and made.id in tv.service.hubs
    assert (await tv.command("voice-admin list", tv.staff)).answers


# --------------------------------------------------------- restarts and trust

async def test_restart(tv):
    await tv.set(empty_seconds=5)
    kept, emptied, gone = await tv.create(tv.ann), await tv.create(tv.bo), await tv.create(tv.cy)
    await tv.press("lock", tv.ann, kept)
    await tv.set(empty_seconds=0)
    assert await tv.doppler.registry.unload("tempvoice")
    assert not tv.bot.extra_events.get("on_voice_state_update")
    tv.bo.voice = tv.cy.voice = None
    tv.guild.channels.remove(gone)
    tv.guild.put(tv.staff, tv.hub)
    await tv.doppler.registry.load("tempvoice")
    await tv.settle()
    assert emptied not in tv.guild.channels
    assert set(tv.rooms) == {kept.id, tv.staff.voice.channel.id} and tv.rooms[kept.id].locked
    assert "unlocked" in (await tv.press("lock", tv.ann, kept)).last


async def test_an_outage_forgets_nothing(tv):
    channel = await tv.create(tv.ann)
    tv.guild.unavailable = True
    tv.guild.channels.remove(channel)
    await tv.service.look()
    await tv.service.check(channel.id)
    assert channel.id in tv.rooms


async def test_unloading_waits_for_running_work(tv):
    tv.guild.delay = 0.03
    tv.guild.put(tv.ann, tv.hub)
    await tv.settle(5)
    service = tv.service
    assert await tv.doppler.registry.unload("tempvoice")
    assert len(service.rooms) == 1 and tv.ann.voice.channel.id in service.rooms and not service._tasks


async def test_load_while_offline(doppler, http):
    harness = Harness(doppler, http)
    doppler.bot.online.clear()
    doppler.install(ROOT / "tempvoice")
    assert await doppler.registry.load("tempvoice"), doppler.registry.errors
    status, body = await harness.call("GET", "/overview")
    assert status == 200 and body["connected"] is False
    assert (await harness.call("PUT", "/hub", {"id": str(harness.hub.id)}))[0] == 503


async def test_untrusted_source(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "tempvoice")
    doppler.set_trusted(False)
    assert await doppler.registry.load("tempvoice"), doppler.registry.errors
    assert (await harness.call("GET", "/overview"))[0] == 404
    await harness.command("voice-admin add", harness.staff, channel=harness.hub)
    assert await harness.create(harness.ann)


async def test_failed_setup_leaves_nothing(doppler, http, monkeypatch):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "tempvoice")
    monkeypatch.setattr(doppler.bot, "add_view", lambda view: 1 / 0)
    assert not await doppler.registry.load("tempvoice")
    monkeypatch.undo()
    assert not harness.bot.cogs and not harness.bot.tree.get_commands()


async def test_newer_database_is_refused(tv, module):
    await tv.service.store.db.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError):
        await tv.service.store.migrate()


# ------------------------------------------------------------------ the page

async def test_page(tv):
    channel = await tv.create(tv.ann)
    await tv.join(tv.bo, channel)
    status, body = await tv.call("GET", "/overview")
    assert status == 200 and json.dumps(body, allow_nan=False)
    room = body["rooms"][0]
    assert room["id"] == str(channel.id) and room["owner"] == "Ann" and room["people"] == ["Ann", "Bo"]
    assert body["hubs"][0]["rooms"] == 1 and body["hubs"][0]["problems"] == [] and body["created"] == 1
    assert [c["name"] for c in body["options"]["channels"]] == ["Lounge"]
    for action, key, value in (("lock", "locked", True), ("hide", "hidden", True), ("show", "hidden", False),
                               ("unlock", "locked", False)):
        assert (await tv.call("POST", "/room", {"id": room["id"], "action": action}))[0] == 200
        assert getattr(tv.rooms[channel.id], key) is value
    assert (await tv.call("GET", "/overview"))[1]["profiles"] == 0
    assert (await tv.call("POST", "/room", {"id": room["id"], "action": "delete"}))[0] == 200
    assert (await tv.call("POST", "/room", {"id": room["id"], "action": "delete"}))[0] == 404
    assert (await tv.call("POST", "/forget"))[0] == 200


async def test_page_edits_creator_channels(tv):
    values = {"name": " Team {number} ", "user_limit": 5, "bitrate": 384, "locked": True, "hidden": False,
              "most": 3, "source": "hub", "category_id": str(tv.category.id), "role_id": "0"}
    status, made = await tv.call("POST", "/hub", {"title": "Start here", "place": str(tv.category.id), **values})
    assert status == 200 and made["channel"] == "Start here"
    hub = tv.service.hubs[int(made["id"])]
    assert hub.name == "Team {number}" and hub.locked is True
    await tv.join(tv.ann, tv.guild.get_channel(hub.channel_id))
    assert tv.ann.voice.channel.name == "Team 1" and tv.ann.voice.channel.bitrate == 96000
    assert (await tv.call("PUT", "/hub", {"id": made["id"], "most": 7}))[0] == 200
    assert tv.service.hubs[hub.channel_id].most == 7 and tv.service.hubs[hub.channel_id].name == "Team {number}"
    assert [h.most for h in await tv.service.store.hubs()] == [0, 7]
    assert (await tv.call("POST", "/hub/remove", {"id": made["id"], "delete_channel": True}))[0] == 200
    assert tv.guild.get_channel(hub.channel_id) is None and tv.ann.voice.channel.id in tv.rooms


async def test_new_creator_channels_keep_a_category_private(tv):
    secret = tv.guild.make(Category, "Secret", None, {
        tv.guild.everyone: rule(view_channel=False), tv.guild.me: rule(view_channel=True)})
    status, made = await tv.call("POST", "/hub", {"title": "X", "place": str(secret.id)})
    assert status == 200 and tv.can(tv.ann, tv.guild.get_channel(int(made["id"])))[0] is False


async def test_page_refuses_nonsense(tv):
    hub = str(tv.hub.id)
    text = tv.guild.channel("text")
    for values in (
        {"name": ""}, {"name": 5}, {"name": "x" * 81}, {"user_limit": 100}, {"user_limit": True}, {"user_limit": None},
        {"bitrate": 7}, {"bitrate": "64"}, {"locked": 1}, {"hidden": None}, {"most": -1}, {"source": "me"},
        {"category_id": str(tv.lounge.id)}, {"category_id": 5}, {"role_id": "1"}, {"role_id": str(tv.guild.id)},
        {"role_id": "٣"}, {"category_id": "9" * 20},
    ):
        assert (await tv.call("PUT", "/hub", {"id": hub, **values}))[0] == 400, values
        assert (await tv.call("POST", "/hub", {"title": "A", "place": "0", **values}))[0] == 400, values
    for channel_id in (None, 1, "x", "1", str(text.id), str(tv.category.id)):
        assert (await tv.call("PUT", "/hub", {"id": channel_id}))[0] == 400
    room = await tv.create(tv.ann)
    assert (await tv.call("PUT", "/hub", {"id": str(room.id)}))[0] == 400
    for body in ({"title": "", "place": "0"}, {"title": 1, "place": "0"}, {"title": "A"}, {"title": "A", "place": "1"}):
        assert (await tv.call("POST", "/hub", body))[0] == 400
    assert (await tv.call("POST", "/hub/remove", {"id": "1"}))[0] == 404
    assert (await tv.call("POST", "/hub/remove", {"id": hub, "delete_channel": "yes"}))[0] == 400
    for body in ({"id": str(room.id)}, {"id": str(room.id), "action": ["lock"]}, {"id": 1, "action": "lock"}, []):
        assert (await tv.call("POST", "/room", body))[0] == 400
    assert (await tv.call("POST", "/room", data=b"{"))[0] == 400
    assert (await tv.call("POST", "/room", data=b"x" * 70_000))[0] == 413
    assert list(tv.service.hubs) == [tv.hub.id]


async def test_settings(tv):
    assert (await tv.doppler.registry.describe())[0]["settings_schema"] == []
    status, body = await tv.call("PUT", "/settings", {"values": {"owner_gone": "pass", "empty_seconds": 9}})
    assert status == 200 and {f["key"]: f["value"] for f in body["fields"]}["owner_gone"] == "pass"
    assert (await tv.call("PUT", "/settings", {"values": {"empty_seconds": -1}}))[0] == 400
    await tv.set(empty_seconds=-5, owner_gone="nonsense")
    config = await tv.service.config()
    assert config["empty_seconds"] == 0 and config["owner_gone"] == "claim"


async def test_controls_in_a_channel_of_their_own(tv):
    """One message whose buttons change whichever channel somebody is in."""
    text = tv.guild.channel("voice-controls")
    await tv.service.post_controls(text.id)
    first = text.messages[0]
    assert "Lock or unlock" in first.buttons and await tv.service.controls() == (text.id, first.id)

    channel = await tv.create(tv.ann)
    await tv.press("lock", tv.ann, text)
    assert tv.service.rooms[channel.id].locked
    form = (await tv.press("name", tv.ann, text)).modal
    assert form.room_id == channel.id and form.text.default == channel.name
    assert "Join a temporary voice channel first" in (await tv.press("lock", tv.bo, text)).last

    await tv.service.post_controls(text.id)
    assert len(text.messages) == 1 and text.messages[0].id != first.id
    await tv.service.remove_controls()
    assert text.messages == [] and await tv.service.controls() == (0, 0)
