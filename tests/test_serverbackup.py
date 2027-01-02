"""Server Backup: what is saved, comparing, restoring, other plugins, commands and the page's endpoints."""

import asyncio
import importlib
import json
import time
from datetime import timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

from dopplerbot.plugins import endpoints

ALLOW, DENY = discord.PermissionOverwrite(view_channel=True), discord.PermissionOverwrite(view_channel=False)
ADMIN = discord.Permissions(administrator=True)


class Role(fakes.Role):
    def __init__(self, guild, name, position, permissions=0, colour=0, hoist=False, mentionable=False):
        super().__init__(guild, name, position=position, permissions=permissions, mentionable=mentionable)
        self._colour, self._secondary_colour, self._tertiary_colour = colour, None, None
        self.hoist, self.unicode_emoji = hoist, None

    async def edit(self, *, reason, **options):
        await self.guild.request("edit_role")
        for name, value in options.items():
            if name == "permissions":
                self._permissions = value.value
            elif name == "colour":
                self._colour = value
            else:
                setattr(self, name, value)
        return self


class _Channel:
    category = property(lambda self: self.guild.get_channel(self.category_id))
    overwrites = property(lambda self: dict(self.rules))

    def __init__(self, guild, name, category=None, rules=None, position=0, **options):
        self.guild, self.id, self.name, self.position = guild, fakes.next_id(), name, position
        self.category_id, self.rules = category.id if category else None, dict(rules or {})
        self.nsfw, self.topic, self.slowmode_delay = False, None, 0
        self.default_auto_archive_duration, self.default_thread_slowmode_delay = 1440, 0
        self.bitrate, self.user_limit, self.rtc_region = 64000, 0, None
        self.video_quality_mode = discord.VideoQualityMode.auto
        self._type = self.kind.value
        for key, value in options.items():
            setattr(self, key, value)

    type = property(lambda self: discord.ChannelType(self._type))

    async def edit(self, *, reason, **options):
        await self.guild.request("edit_channel", **options)
        if "category" in options:
            category = options.pop("category")
            self.category_id = category.id if category else None
        if "overwrites" in options:
            self.rules = options.pop("overwrites")
        for name, value in options.items():
            setattr(self, name, value)

    async def set_permissions(self, target, *, overwrite, reason):
        await self.guild.request("set_permissions")
        self.rules[target] = overwrite


class Text(_Channel, discord.TextChannel):
    kind = discord.ChannelType.text


class Voice(_Channel, discord.VoiceChannel):
    kind = discord.ChannelType.voice
    type = discord.ChannelType.voice


class Category(_Channel, discord.CategoryChannel):
    kind = type = discord.ChannelType.category


class Forum(_Channel, discord.ForumChannel):
    kind = discord.ChannelType.forum
    default_reaction_emoji = default_sort_order = None
    default_layout = discord.ForumLayoutType.gallery_view
    available_tags = ()


class Server(fakes.Guild):
    """Like Discord: deleting a role or category also changes what used it."""

    features = ("COMMUNITY",)
    emojis = ()
    bitrate_limit = 96000
    member_count = 5

    def setup(self):
        self.everyone = self.default_role = Role(self, "@everyone", 0)
        self.everyone.id = self.id
        self.roles, self.log, self.errors, self.pause = [self.everyone], [], {}, None
        self.bot_role = self.new_role("Doppler", 50, permissions=ADMIN.value)
        self.me.roles, self.me.bot = [self.everyone, self.bot_role], True
        self.me.guild_permissions = discord.Permissions.all()
        self.members = [self.me]

    async def request(self, action, /, **options):
        self.log.append((action, options))
        await asyncio.sleep(0)
        if self.pause:
            await self.pause.wait()
        if error := self.errors.get(action):
            raise error

    def new_role(self, name, position, **options):
        self.roles.append(Role(self, name, position, **options))
        return self.roles[-1]

    def new(self, kind, name, category=None, rules=None, **options):
        self.channels.append(kind(self, name, category, rules, position=len(self.channels), **options))
        return self.channels[-1]

    def member(self, name, *roles, **options):
        member = fakes.Member(self, name, roles=[self.everyone, *roles], joined_days=100, **options)
        self.members.append(member)
        return member

    def drop(self, thing):
        if isinstance(thing, Role):
            self.roles.remove(thing)
            for channel in self.channels:
                channel.rules.pop(thing, None)
            for member in self.members:
                member.roles = [role for role in member.roles if role is not thing]
        else:
            self.channels.remove(thing)
            for channel in self.channels:
                if channel.category_id == thing.id:
                    channel.category_id = None

    async def create_role(self, *, name, permissions, colour, hoist, mentionable, reason, **options):
        await self.request("create_role", **options)
        for role in self.roles[1:]:
            role.position += 1
        return self.new_role(name, 1, permissions=permissions.value, colour=colour, hoist=hoist,
                             mentionable=mentionable)

    async def edit_role_positions(self, positions, *, reason):
        await self.request("positions")
        for role, position in positions.items():
            role.position = position

    async def _create(self, kind, name, *, overwrites, position, reason, category=None, **options):
        await self.request("create_channel", name=name)
        made = self.new(kind, name, category, overwrites, **options)
        made.position = position
        return made

    async def create_category(self, name, **options):
        return await self._create(Category, name, **options)

    async def create_text_channel(self, name, *, news, **options):
        made = await self._create(Text, name, **options)
        made._type = (discord.ChannelType.news if news else discord.ChannelType.text).value
        return made

    async def create_voice_channel(self, name, **options):
        return await self._create(Voice, name, **options)

    async def create_forum(self, name, *, media, **options):
        return await self._create(Forum, name, **options)


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        guild = self.guild
        guild.__class__ = Server
        guild.setup()
        self.muted = guild.new_role("Muted", 1)
        self.vip = guild.new_role("VIP", 2, colour=0xFFAA00, hoist=True)
        self.mod = guild.new_role("Mod", 3, permissions=discord.Permissions(ban_members=True).value)
        for place, role in enumerate((self.muted, self.vip, self.mod), start=1):
            role.position = place
        self.kim, self.alex = guild.member("Kim", self.vip), guild.member("Alex", self.vip, self.mod)
        self.staff = guild.new(Category, "Staff", rules={guild.everyone: DENY, self.mod: ALLOW})
        self.general = guild.new(Text, "general", rules={self.muted: discord.PermissionOverwrite(send_messages=False)})
        self.private = guild.new(Text, "staff-chat", self.staff, {guild.everyone: DENY, self.mod: ALLOW},
                                 topic="Secret", slowmode_delay=5)
        self.lounge = guild.new(Voice, "VIP lounge", rules={self.vip: ALLOW}, bitrate=96000, user_limit=4)
        self.forum = guild.new(Forum, "ideas", available_tags=[discord.ForumTag(name="New", emoji="✨")])

    plugin = property(lambda self: self.doppler.registry.loaded["serverbackup"].instance)
    service = property(lambda self: self.plugin.service)

    def named(self, name, kind=None):
        return [one for one in (*self.guild.roles, *self.guild.channels) if one.name == name]

    async def call(self, method, path, body=None):
        async with self._http.request(method, f"/serverbackup{path}", json=body) as response:
            return response.status, await response.json()

    async def backup(self, name=""):
        status, made = await self.call("POST", "/create", {"name": name})
        assert status == 200, made
        return made["id"]

    async def compare(self, number):
        status, plan = await self.call("GET", f"/compare?id={number}")
        assert status == 200, plan
        return {item["key"]: item for item in plan["items"]}

    async def finish(self):
        if self.service._job:
            await asyncio.wait_for(asyncio.shield(self.service._job), 5)
        return (await self.service.overview())["last"]

    async def restore(self, number, keys=None, **options):
        keys = keys or [key for key, item in (await self.compare(number)).items() if item["selected"]]
        status, answer = await self.call("POST", "/restore", {"id": number, "items": keys, **options})
        assert status == 200, answer
        return await self.finish()

    async def command(self, name, user, /, **arguments):
        cog = self.bot.get_cog("BackupCog")
        command = {c.name: c for c in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user, self.general)
        try:
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


@pytest.fixture
async def server(doppler, http):
    doppler.install(ROOT / "serverbackup")
    harness = Harness(doppler, http)
    assert await doppler.registry.load("serverbackup"), doppler.registry.errors
    await harness.plugin.settings.set("every", "0")   # Tests decide when a backup is made.
    for _ in range(200):
        if harness.service._task and not harness.service._running:
            break
        await asyncio.sleep(0.01)
    for backup in await harness.service.store.all():
        await harness.service.store.delete(backup["id"])
    return harness


def destroy(server):
    for thing in (server.vip, server.mod, server.staff, server.private, server.lounge, server.forum):
        server.guild.drop(thing)


# ------------------------------------------------------------------ restoring


async def test_an_unchanged_server_has_nothing_to_restore(server):
    number = await server.backup()
    assert await server.compare(number) == {}
    status, _ = await server.call("POST", "/restore", {"id": number, "items": []})
    assert status == 409 and server.guild.log == []


async def test_restores_what_was_deleted(server):
    number = await server.backup()
    destroy(server)
    items = await server.compare(number)
    assert items[f"role:{server.vip.id}"]["notes"] == []   # Its only channel is gone as well.
    assert items[f"holders:{server.vip.id}"]["selected"] and not items[f"holders:{server.mod.id}"]["selected"]

    last = await server.restore(number)
    assert last["status"] == "done" and last["report"]["failed"] == []
    assert (last["report"]["roles"], last["report"]["channels"]) == (2, 4)
    (vip,), (mod,), (staff,), (private,) = map(server.named, ("VIP", "Mod", "Staff", "staff-chat"))
    assert vip.id != server.vip.id and (vip.colour.value, vip.hoist) == (0xFFAA00, True)
    assert server.muted.position < vip.position < mod.position < server.guild.bot_role.position
    assert private.category_id == staff.id and (private.topic, private.slowmode_delay) == ("Secret", 5)
    # Private stays private, for the new role.
    assert private.rules == {server.guild.everyone: DENY, mod: ALLOW}
    (lounge,) = server.named("VIP lounge")
    assert (lounge.bitrate, lounge.user_limit, lounge.rules) == (96000, 4, {vip: ALLOW})
    (forum,) = server.named("ideas")
    assert [(tag.name, str(tag.emoji)) for tag in forum.available_tags] == [("New", "✨")]
    # Staff roles are only given back when somebody asks for it.
    assert vip in server.kim.roles and vip in server.alex.roles and mod not in server.alex.roles

    again = await server.compare(number)
    assert list(again) == [f"holders:{server.mod.id}"] and again[f"holders:{server.mod.id}"]["powerful"]
    await server.restore(number, [f"holders:{server.mod.id}"])
    assert mod in server.alex.roles and await server.compare(number) == {}


async def test_restoring_twice_follows_the_new_ids(server):
    number = await server.backup()
    for _ in range(3):
        for role in server.named("VIP"):
            server.guild.drop(role)
        await server.restore(number)
        assert len(server.named("VIP")) == 1
    (vip,) = server.named("VIP")
    assert set((await server.service.store.moved()).values()) == {vip.id}
    assert server.lounge.rules == {vip: ALLOW}   # A surviving channel lets the new role in again.


async def test_surviving_channels_return_to_their_category(server):
    number = await server.backup()
    server.guild.drop(server.staff)
    items = await server.compare(number)
    assert list(items) == [f"channel:{server.staff.id}"]
    await server.restore(number)
    (staff,) = server.named("Staff")
    assert server.private.category_id == staff.id


async def test_changes_are_only_undone_when_asked(server):
    number = await server.backup()
    server.guild.everyone._permissions = ADMIN.value
    server.general.name, server.private.rules = "hacked", {}
    server.guild.new(Text, "new-one")
    items = await server.compare(number)
    assert not any(item["selected"] for item in items.values())
    assert items[f"role:{server.guild.id}"]["changes"] == ["Permissions: loses Administrator"]
    assert items[f"channel:{server.general.id}"]["changes"] == ["Name: hacked → general"]
    assert items[f"channel:{server.private.id}"]["changes"] == ["Permissions for @everyone, @Mod"]
    last = await server.restore(number, list(items))
    assert last["report"]["changed"] == 3 and await server.compare(number) == {}
    assert server.general.name == "general" and server.guild.everyone._permissions == 0
    assert server.private.rules == {server.guild.everyone: DENY, server.mod: ALLOW}
    assert server.named("new-one")   # Nothing is ever deleted.


async def test_members_who_joined_again_stay_without_their_roles(server):
    number = await server.backup()
    server.guild.drop(server.vip)
    server.kim.joined_at = discord.utils.utcnow() + timedelta(seconds=5)
    assert (await server.compare(number))[f"holders:{server.vip.id}"]["members"] == 1
    await server.restore(number)
    (vip,) = server.named("VIP")
    assert vip not in server.kim.roles and vip in server.alex.roles


async def test_something_made_again_by_hand_is_not_doubled(server):
    number = await server.backup()
    server.guild.drop(server.general)
    server.guild.new(Text, "general")
    item = (await server.compare(number))[f"channel:{server.general.id}"]
    assert not item["selected"] and "second one" in item["notes"][0]


async def test_a_bot_without_administrator_never_opens_a_channel(server):
    number = await server.backup()
    server.guild.me.guild_permissions = discord.Permissions(manage_roles=True, manage_channels=True)
    server.guild.drop(server.mod)
    server.guild.drop(server.private)
    items = await server.compare(number)
    private, mod = items[f"channel:{server.private.id}"], items[f"role:{server.mod.id}"]
    assert "View Channel" in private["blocked"] and not private["selected"]
    assert "Ban Members" in mod["notes"][0]
    await server.restore(number, [f"role:{server.mod.id}", f"channel:{server.private.id}"])
    assert server.named("staff-chat") == []
    assert server.named("Mod")[0]._permissions == 0


async def test_roles_above_the_bots_own(server):
    number = await server.backup()
    server.vip._colour = 1
    server.guild.bot_role.position = 2
    server.vip.position = 9
    item = (await server.compare(number))[f"role:{server.vip.id}"]
    assert "above the bot's own" in item["blocked"]
    assert any("above the bot's own" in text for text in (await server.service.overview())["trouble"])


def test_order_of_restored_roles():
    order_roles = importlib.import_module("serverbackup.restore").order_roles
    assert order_roles([1, 4, 9], [2, 3], [1, 2, 3, 4, 9], 9) == ([1, 2, 3, 4, 9], False)
    assert order_roles([1, 9], [0], [0, 1, 9], 9) == ([0, 1, 9], False)
    assert order_roles([1, 9, 10], [11], [1, 9, 10, 11], 9) == ([1, 11, 9, 10], True)


async def test_one_failure_does_not_stop_the_rest(server):
    number = await server.backup()
    destroy(server)
    server.guild.errors["create_role"] = fakes.forbidden()
    last = await server.restore(number)
    assert last["status"] == "done" and last["report"]["channels"] == 4
    assert any(text.startswith("@VIP: Discord refused") for text in last["report"]["failed"])
    (private,) = server.named("staff-chat")
    assert private.rules == {server.guild.everyone: DENY}


async def test_gives_up_when_discord_does_not_answer(server):
    number = await server.backup()
    destroy(server)
    server.guild.errors = dict.fromkeys(("create_role", "create_channel"), TimeoutError())
    last = await server.restore(number)
    assert last["status"] == "stopped" and len(server.guild.log) == 3


async def test_stop_and_only_one_at_a_time(server):
    number = await server.backup()
    destroy(server)
    server.guild.pause = asyncio.Event()
    assert (await server.call("POST", "/restore", {"id": number, "items": [f"role:{server.vip.id}",
                                                                           f"role:{server.mod.id}"]}))[0] == 200
    await asyncio.sleep(0.01)
    assert (await server.service.overview())["running"]["total"] == 2
    for path, body in (("/restore", {"id": number, "items": []}), ("/create", {}), ("/delete", {"id": number})):
        assert (await server.call("POST", path, body))[0] == 409
    assert (await server.call("POST", "/stop"))[0] == 200
    server.guild.pause.set()
    last = await server.finish()
    assert last["status"] == "stopped" and last["report"]["roles"] == 1
    assert (await server.call("POST", "/stop"))[0] == 409


async def test_reload_during_a_restore(server):
    number = await server.backup()
    destroy(server)
    server.guild.pause = asyncio.Event()
    keys = [key for key, item in (await server.compare(number)).items() if item["selected"]]
    await server.call("POST", "/restore", {"id": number, "items": keys})
    asyncio.get_running_loop().call_later(0.05, server.guild.pause.set)
    assert await server.doppler.registry.reload("serverbackup")
    assert (await server.service.overview())["last"]["status"] in ("stopped", "interrupted")
    server.guild.pause = None
    await server.restore(number)
    assert all(len(server.named(name)) == 1 for name in ("VIP", "Mod", "Staff", "staff-chat", "ideas"))


# ------------------------------------------------------------------ backups


async def test_automatic_backups(server):
    service, store = server.service, server.service.store
    await server.plugin.settings.set("every", "6")
    await server.plugin.settings.set("keep", 3)
    await store.write("automatic_at", "0")
    await service.tick()
    await service.tick()   # Not due again.
    (first,) = await store.all()
    assert first["kind"] == "auto" and not first["kept"]

    async def later():
        await store.write("automatic_at", str(int(time.time()) - 6 * 3600))
        await service.tick()
        return await store.all()

    assert len(await later()) == 1   # Nothing has changed.
    for number in range(5):
        server.general.topic = str(number)
        found = await later()
    assert len(found) == 3
    destroy(server)
    newest, good, *_ = await later()
    assert good["kept"] and "were deleted" in good["name"] and not newest["kept"]
    for number in range(5):
        server.general.topic = f"again {number}"
        found = await later()
    assert good["id"] in [one["id"] for one in found]


async def test_restoring_the_oldest_backup_does_not_lose_it(server):
    store = server.service.store
    await server.plugin.settings.set("keep", 3)
    for number in range(3):
        server.general.topic = str(number)
        await server.service._save("auto")
    oldest = (await store.all())[-1]["id"]
    server.guild.drop(server.general)
    await server.restore(oldest)
    assert oldest in [one["id"] for one in await store.all()]
    assert (await store.all())[0]["name"] == "Before a restore"


async def test_members_are_optional(server):
    await server.plugin.settings.set("members", False)
    data = await server.service.store.data(await server.backup())
    assert all(role["members"] == [] for role in data["roles"])


# ------------------------------------------------------------ other plugins


def neighbour(server, plugin_id, service, schema=(), **values):
    api = importlib.import_module("dopplerbot.plugins.api")
    settings = api.ScopedSettings(plugin_id, schema)
    manifest = SimpleNamespace(name=plugin_id.title())
    server.doppler.registry.loaded[plugin_id] = SimpleNamespace(
        manifest=manifest, instance=SimpleNamespace(service=service, settings=settings))
    return settings


async def test_leaves_out_channels_of_other_plugins(server):
    loaded = server.doppler.registry.loaded
    counter, room = server.guild.new(Voice, "Members: 5"), server.guild.new(Voice, "Kim's channel")
    ticket = server.guild.new(Text, "ticket-1")

    async def search(*_):
        return [{"thread_id": ticket.id}, {"thread_id": None}], 2, {}

    async def describe():
        return [{"channel_id": str(counter.id)}]

    async def broken():
        raise RuntimeError

    neighbour(server, "tempvoice", SimpleNamespace(rooms={room.id: None}))
    neighbour(server, "tickets", SimpleNamespace(search=search))
    neighbour(server, "serverstats", SimpleNamespace(describe=describe))
    try:
        data = await server.service.store.data(await server.backup())
        assert not {counter.id, room.id, ticket.id} & {one["id"] for one in data["channels"]}
        neighbour(server, "serverstats", SimpleNamespace(describe=broken))
        assert await server.service.neighbours.passing() == {room.id, ticket.id}
    finally:
        for name in ("tempvoice", "tickets", "serverstats"):
            del loaded[name]


async def test_points_settings_of_other_plugins_at_the_new_ids(server):
    from dopplerbot.plugins.api import PluginSetting, SettingType
    schema = (
        PluginSetting("log", SettingType.CHANNEL, default=0, label="Log channel"),
        PluginSetting("ignored", SettingType.STRING, default="[]", hidden=True),
        PluginSetting("text", SettingType.TEXT, default=""),
        PluginSetting("key", SettingType.SECRET, default=""),
    )
    settings = neighbour(server, "other", None, schema)
    try:
        old, kept = server.private.id, server.general.id
        for key, value in (("log", old), ("ignored", json.dumps([str(old), str(kept)])),
                           ("text", f"See <#{old}> and 9{old}9"), ("key", str(old))):
            await settings.set(key, value)
        number = await server.backup()
        server.guild.drop(server.private)
        last = await server.restore(number, settings=False)
        overview = (await server.call("GET", "/overview"))[1]
        assert len(overview["outdated"]) == 3 and await settings.get("log") == old
        assert "settings" not in last["report"]
        status, answer = await server.call("POST", "/repoint")
        new = server.named("staff-chat")[0].id
        assert status == 200 and len(answer["changed"]) == 3
        assert await settings.all() == {
            "log": new, "ignored": json.dumps([str(new), str(kept)]), "text": f"See <#{new}> and 9{old}9",
            "key": str(old),
        }
        server.guild.drop(server.named("staff-chat")[0])
        last = await server.restore(number)
        assert len(last["report"]["settings"]) == 3
        assert await settings.get("log") == server.named("staff-chat")[0].id
    finally:
        del server.doppler.registry.loaded["other"]


def test_listed_plugins_exist():
    lists = importlib.import_module("serverbackup.neighbours").LISTS
    assert all((ROOT / plugin_id / "plugin.json").is_file() for plugin_id in lists)


# ---------------------------------------------------------- page and commands


async def test_bad_requests(server):
    number = await server.backup("  One   two ")
    for path, body in (
        ("/create", {"name": "x" * 81}), ("/create", {"name": 1}), ("/create", {"name": "\ud800"}), ("/create", []),
        ("/edit", {"id": number, "name": "a"}), ("/edit", {"id": True, "name": "a", "kept": True}),
        ("/restore", {"id": number, "items": "all"}), ("/restore", {"id": number, "items": [1]}),
        ("/restore", {"id": number, "items": [], "settings": 1}), ("/delete", {"id": str(number)}),
        ("/delete", {"id": 2**63}),
    ):
        assert (await server.call("POST", path, body))[0] == 400, (path, body)
    for path in ("/compare", "/compare?id=x", "/compare?id=-1"):
        assert (await server.call("GET", path))[0] == 400
    assert (await server.call("GET", "/compare?id=999"))[0] == 404
    status, edited = await server.call("POST", "/edit", {"id": number, "name": "", "kept": False})
    assert status == 200 and (edited["name"], edited["kept"]) == ("", False)
    assert (await server.call("POST", "/delete", {"id": number}))[0] == 200
    assert (await server.call("GET", "/overview"))[1]["backups"] == []


async def test_not_connected(server):
    number = await server.backup()
    server.bot.online.clear()
    assert (await server.call("GET", "/overview"))[1]["connected"] is False
    for method, path, body in (("GET", f"/compare?id={number}", None), ("POST", "/create", {}),
                               ("POST", "/restore", {"id": number, "items": []})):
        assert (await server.call(method, path, body))[0] == 503


async def test_restore_needs_permissions(server):
    number = await server.backup()
    server.guild.me.guild_permissions = discord.Permissions(manage_roles=True)
    status, answer = await server.call("POST", "/restore", {"id": number, "items": ["x"]})
    assert status == 403 and "Manage Channels" in answer["message"]


async def test_commands(server):
    admin = server.guild.member("Sam", admin=True)
    manager = server.guild.member("Lee", manage_guild=True)
    for name, arguments in (("create", {}), ("list_backups", {}), ("restore", {"number": 1, "confirm": True})):
        answer = await server.command(name.replace("_backups", ""), manager, **arguments)
        assert "Administrator" in answer
    assert "no backup yet" in await server.command("check", admin)
    assert "Saved 5 roles and 5 channels" in await server.command("create", admin, name="Good")
    number = (await server.service.store.all())[0]["id"]
    assert "Nothing" in await server.command("restore", admin, number=number)
    destroy(server)
    assert "@VIP" in await server.command("check", admin)
    assert "6 deleted things" in await server.command("restore", admin, number=number)
    assert server.named("VIP") == []
    assert "Started" in await server.command("restore", admin, number=number, confirm=True)
    await server.finish()
    assert len(server.named("VIP")) == 1
    assert "finished" in await server.command("list", admin)
    assert "No restore" in await server.command("stop", admin)


async def test_works_without_trust(server):
    await server.doppler.registry.unload("serverbackup")
    server.doppler.set_trusted(False)
    assert await server.doppler.registry.load("serverbackup")
    assert endpoints.declared() == []
    (entry,) = [one for one in await server.doppler.registry.describe() if one["id"] == "serverbackup"]
    assert len(entry["settings_schema"]) == 3


# --------------------------------------------------------- the real discord.py


async def test_requests_as_discord_py_sends_them(monkeypatch):
    """A whole server of every kind of channel, with only the requests themselves replaced."""
    snapshot, compare, restore = (importlib.import_module(f"serverbackup.{name}")
                                  for name in ("snapshot", "compare", "restore"))
    ids = iter(range(300, 400))

    def role(number, name, position, permissions="0", **more):
        return {"id": str(number), "name": name, "position": position, "permissions": permissions, "color": 5,
                "colors": {"primary_color": 5, "secondary_color": 6, "tertiary_color": None}, "hoist": False,
                "managed": False, "mentionable": False, "unicode_emoji": "🔥", "flags": 0, **more}

    def channel(number, kind, **more):
        return {"id": str(number), "type": kind, "name": f"c{number}", "position": number, "parent_id": None,
                "bitrate": 64000, "user_limit": 0,
                "permission_overwrites": [{"id": "11", "type": 0, "allow": "1024", "deny": "2048"},
                                          {"id": "77", "type": 1, "allow": "0", "deny": "1024"}], **more}

    everyone, bot = role(1, "@everyone", 0), role(10, "Bot", 5, "8")
    channels = [
        channel(20, 4),
        *(channel(number, kind, parent_id="20") for number, kind in ((21, 0), (22, 5), (23, 2), (24, 13))),
        *(channel(number, kind, parent_id="20", default_forum_layout=0, default_sort_order=1, flags=0,
                  default_reaction_emoji={"emoji_id": None, "emoji_name": "👍"},
                  available_tags=[{"id": "5", "name": "Tag", "moderated": True, "emoji_id": None, "emoji_name": "✨"}])
          for number, kind in ((25, 15), (26, 16))),
    ]

    def guild_of(roles, channels):
        state = discord.Client(intents=discord.Intents.all())._connection
        state.user = SimpleNamespace(id=2)
        people = [{"user": {"id": str(number), "username": "x", "discriminator": "0", "avatar": None},
                   "roles": [str(one) for one in own], "joined_at": "2020-01-01T00:00:00+00:00", "flags": 0}
                  for number, own in ((2, [10]), (3, [11] if len(roles) > 2 else []))]
        guild = discord.Guild(state=state, data={
            "id": "1", "name": "g", "roles": roles, "channels": channels, "members": people, "member_count": 2,
            "features": ["COMMUNITY", "ROLE_ICONS", "ENHANCED_ROLE_COLORS"], "owner_id": "3"})
        return guild, state.http

    saved = json.loads(json.dumps(snapshot.take(guild_of([everyone, bot, role(11, "VIP", 2, "1024")], channels)[0],
                                                members=True)))
    kinds = ["category", "text", "news", "voice", "stage", "forum", "media"]
    assert [one["kind"] for one in saved["channels"]] == kinds
    survivor = channel(21, 0, topic="changed")
    survivor["permission_overwrites"] = []
    guild, http = guild_of([everyone, bot], [survivor])
    live = snapshot.take(guild, members=True)
    sent = []

    def answer(name, reply=lambda *a, **k: None):
        async def request(*arguments, reason=None, **options):
            options.pop("overwrites", None)   # The real one ignores what it does not know.
            sent.append((name, arguments, json.loads(json.dumps(options))))
            return reply(*arguments, **options)
        monkeypatch.setattr(http, name, request)

    answer("create_role", lambda *_, **options: role(next(ids), options["name"], 1))
    answer("move_role_position", lambda *_, **options: [])
    answer("create_channel", lambda _, kind, **options: {
        **channel(next(ids), kind), "flags": 0, "available_tags": [], "default_forum_layout": 0, **{
            key: value for key, value in options.items() if key in ("name", "position")}})
    for name in ("edit_channel", "edit_channel_permissions", "add_role"):
        answer(name)

    async def moved(*_):
        pass

    comparison = compare.Comparison(saved, live, {}, compare.Reach.of(guild), snapshot.people(guild), time.time())
    run = restore.Restore(guild, comparison, comparison.items, moved, "test")
    assert await run.run() and run.report["failed"] == [] and run.report["notes"] == []
    assert run.done == run.total
    made = [(arguments[1], options) for name, arguments, options in sent if name == "create_channel"]
    assert [kind for kind, _ in made] == [4, 5, 2, 13, 15, 16]
    vip = run.made[11].id
    for _, options in made:
        rules = {(one["type"], int(one["id"])): (one["allow"], one["deny"]) for one in options["permission_overwrites"]}
        assert rules == {(0, vip): (1024, 2048), (1, 77): (0, 1024)}
    assert made[4][1]["available_tags"][0]["name"] == "Tag"
    edits = [options for name, _, options in sent if name == "edit_channel"]
    assert {"parent_id": run.made[20].id} in edits   # Back into its category.
    assert any(options.get("topic") == "" for options in edits)
    (given,) = [arguments for name, arguments, _ in sent if name == "add_role"]
    assert given == (1, 3, vip)


async def test_the_real_plugins_name_their_channels(server):
    """What neighbours.py asks for is not made up."""
    for plugin_id in ("tempvoice", "games", "tickets", "serverstats"):
        server.doppler.install(ROOT / plugin_id)
        assert await server.doppler.registry.load(plugin_id), server.doppler.registry.errors
    service = server.doppler.registry.loaded["tickets"].instance.service
    await service.store.db.execute(
        "INSERT INTO tickets (status, opener_id, opener_name, category_key, category_label, subject, thread_id, "
        "created_at, last_activity_at) VALUES ('closed', 1, 'x', 'x', 'x', 'x', 4242, 1, 1)")
    await server.doppler.registry.loaded["serverstats"].instance.service.store.db.execute(
        "INSERT INTO counters (channel_id, kind, role_id, template, name) VALUES (4343, 'bots', 0, '{count}', '1')")
    server.doppler.registry.loaded["tempvoice"].instance.service.rooms[4444] = None
    games = server.doppler.registry.loaded["games"].instance.service
    games.rooms.rooms[4545] = None
    assert await server.service.neighbours.passing() == {4242, 4343, 4444, 4545}
    del games.rooms.rooms[4545]
    del server.doppler.registry.loaded["tempvoice"].instance.service.rooms[4444]
