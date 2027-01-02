"""Auto Setup in every plugin that has it: the plan, creating, permissions, checking, undoing and mistakes."""

import importlib
import json
from types import SimpleNamespace

import discord
import fakes
import pytest
import sync_shared
from conftest import ROOT

PLUGINS = sorted(path.parent.name for path in ROOT.glob("*/recipe.py"))
PAGES = [name for name in PLUGINS if (ROOT / name / "page.html").is_file()]
MANY = ("manage_channels", "manage_roles", "view_channel", "send_messages", "embed_links", "attach_files",
        "read_message_history", "add_reactions", "manage_messages", "manage_threads", "create_public_threads",
        "create_private_threads", "send_messages_in_threads", "connect", "move_members", "moderate_members",
        "view_audit_log", "manage_guild", "kick_members", "ban_members", "use_application_commands", "speak", "stream")


def permissions_for(channel, who):
    """Discord's own calculation."""
    guild = channel.guild
    roles = [who] if isinstance(who, discord.Role) else who.roles
    if guild.default_role not in roles:
        roles = [guild.default_role, *roles]
    value = 0
    for role in roles:
        value |= role.permissions.value
    if not isinstance(who, discord.Role):
        value |= who.guild_permissions.value
    if discord.Permissions(value).administrator:
        return discord.Permissions.all()
    rules = {target.id: overwrite.pair() for target, overwrite in channel.permissions.items()}

    def apply(value, pairs):
        allow = deny = 0
        for pair in pairs:
            allow, deny = allow | pair[0].value, deny | pair[1].value
        return value & ~deny | allow

    value = apply(value, [rules[guild.id]] if guild.id in rules else [])
    value = apply(value, [rules[role.id] for role in roles if role.id in rules and role.id != guild.id])
    return discord.Permissions(apply(value, [rules[who.id]] if who.id in rules and who not in roles else []))


class Channel(fakes.TextChannel):
    slow = 0
    permissions_for = permissions_for
    topic = None

    async def send(self, content=None, *, embed=None, embeds=(), files=None, view=None, **options):
        message = await super().send(content, embed=embed or next(iter(embeds), None), view=view)
        message.reactions = []
        return message


class Category(fakes.CategoryChannel):
    permissions_for = permissions_for
    overwrites = fakes.TextChannel.overwrites

    def __init__(self, guild, name):
        super().__init__(guild, name)
        self.permissions = {}

    delete = fakes.TextChannel.delete


class Strict:
    """Refuses what Discord refuses: changing permissions the bot does not have itself."""

    async def set_permissions(self, who, *, overwrite, reason):
        assert reason
        me = self.guild.me
        assert self.permissions_for(me).view_channel and self.permissions_for(me).manage_roles
        old = self.permissions.pop(who, None)
        pairs = [(o.pair() if o else (discord.Permissions.none(),) * 2) for o in (old, overwrite)]
        changed = sum(a.value ^ b.value for a, b in zip(*pairs, strict=True)) and (
            (pairs[0][0].value ^ pairs[1][0].value) | (pairs[0][1].value ^ pairs[1][1].value))
        assert me.guild_permissions.administrator or not changed & ~me.guild_permissions.value
        if overwrite is not None:
            self.permissions[who] = overwrite


class Voice(discord.VoiceChannel):
    category = None
    members = ()
    user_limit, bitrate = 0, 64000
    permissions_for = permissions_for
    overwrites = fakes.TextChannel.overwrites
    delete = fakes.TextChannel.delete

    def __init__(self, guild, name):
        self.guild, self.id, self.name = guild, fakes.next_id(), name
        self.permissions, self.category_id = {}, None


Channel.set_permissions = Voice.set_permissions = Strict.set_permissions


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self.http, self.guild = doppler, http, doppler.guild
        guild = self.guild
        guild.bitrate_limit, guild.premium_tier, guild.emojis, guild.rules_channel = 96000, 0, [], None
        guild.afk_channel = None
        guild.name = "Testing"
        everyone = ("view_channel", "send_messages", "read_message_history", "connect", "send_messages_in_threads",
                    "use_application_commands", "add_reactions")
        guild.default_role._permissions = discord.Permissions(**dict.fromkeys(everyone, True)).value
        self.top = guild.role("Doppler", position=50)
        guild.me.roles = [guild.default_role, self.top]
        guild.me.bot = True
        self.allow(*MANY)
        guild.members = [guild.me]
        for kind, make in (("text_channel", Channel), ("voice_channel", Voice), ("category", Category)):
            setattr(guild, f"create_{kind}", self.maker(make))
        guild.create_role = self.make_role
        guild.by_category = self.by_category
        self.verifier = False
        self.refuse = None      # A name that Discord refuses to create.

    def allow(self, *names):
        self.guild.me.guild_permissions = discord.Permissions(**dict.fromkeys(names, True))

    def by_category(self):
        rest = [c for c in self.guild.channels if not isinstance(c, Category)]
        return [(place, [c for c in rest if c.category is place]) for place in (None, *self.guild.categories)]

    def add(self, name, kind=Channel, category=None):
        channel = kind(self.guild, name)
        if category is not None:
            channel.category, channel.category_id = category, category.id
        self.guild.channels.append(channel)
        return channel

    def maker(self, kind):
        async def create(name, *, category=None, overwrites=None, topic=None, reason=None, **options):
            assert reason
            if name == self.refuse:
                raise fakes.forbidden()
            own = self.guild.me.guild_permissions.value & ~discord.Permissions(manage_roles=True).value
            for allow, deny in (overwrite.pair() for overwrite in (overwrites or {}).values()):
                assert not (allow.value | deny.value) & ~own, "Discord refuses permissions the bot does not have"
            channel = self.add(name, kind, category)
            channel.permissions = dict(overwrites or {})
            channel.topic, channel.slow = topic, options.get("slowmode_delay", 0)
            return channel
        return create

    async def make_role(self, *, name, permissions=None, mentionable=False, hoist=False, colour=None, reason):
        if name == self.refuse:
            raise fakes.forbidden()
        role = self.guild.role(name, mentionable=mentionable, permissions=permissions.value if permissions else 0)
        role.hoist, role._colour = hoist, colour.value if colour else 0
        return role

    async def load(self, name):
        self.name = name
        self.doppler.install(ROOT / name)
        if self.verifier:
            self.doppler.registry.manifests["verifier"] = SimpleNamespace(id="verifier")
        assert await self.doppler.registry.load(name), self.doppler.registry.errors
        self.plugin = self.doppler.registry.loaded[name].instance
        self.setup = self.plugin.auto_setup
        if name == "freegames":
            async def post():
                raise importlib.import_module(f"{type(self.plugin).__module__.rpartition('.')[0]}.errors").GamesError(
                    "No games are free.")
            self.plugin.service.post = post
        return self

    async def run(self, choices=None, details=None):
        plan = await self.setup.plan(choices or {}, details)
        assert not plan["blockers"], plan["blockers"]
        await self.setup.start(choices or {}, plan["plan"], details)
        await self.setup.task
        return self.setup.progress

    async def undo(self, delete=True):
        await self.setup.start_undo(delete)
        await self.setup.task
        return self.setup.progress

    def named(self, name):
        return next(item for item in (*self.guild.channels, *self.guild.roles) if item.name == name)

    async def call(self, method, path, body=None):
        async with self.http.request(method, f"/{self.name}{path}", json=body) as response:
            return response.status, await response.json()

    def value(self, plan, key):
        return next(row["value"] for row in plan["rows"] if row["key"] == key)


@pytest.fixture
def server(doppler, http, monkeypatch):
    async def delete(role, *, reason):
        assert reason
        role.guild.roles.remove(role)
    monkeypatch.setattr(fakes.Role, "delete", delete)
    # Only for this test: others give their server a list of their own.
    channels = property(lambda guild: [c for c in guild.channels if isinstance(c, fakes.TextChannel)])
    monkeypatch.setattr(fakes.Guild, "text_channels", channels, raising=False)
    return Harness(doppler, http)


def test_every_copy_is_the_same():
    assert sync_shared.main(["--check"]) == 0


@pytest.mark.parametrize("name", PLUGINS)
async def test_sets_up_checks_and_undoes(server, name):
    await server.load(name)
    channels, roles = list(server.guild.channels), list(server.guild.roles)
    before = {key: value for key, value in (await server.plugin.settings.all()).items() if key != "controls"}
    first = await server.setup.plan()
    assert first["steps"] and not first["blockers"]
    assert server.guild.channels == channels and server.guild.roles == roles, "looking changes nothing"

    progress = await server.run()
    assert progress["error"] is None, progress
    made = [item for item in (*server.guild.channels, *server.guild.roles) if item not in (*channels, *roles)]
    assert made
    for channel in server.guild.channels:
        if isinstance(channel, Channel):
            assert channel.permissions_for(server.guild.me).send_messages
            assert channel.messages or name == "freegames" or channel.name in ("staff-applications",)

    again = await server.setup.plan()
    assert again["steps"] == [] or all(step.startswith("Use ") for step in again["steps"]), again["steps"]
    found = (await server.setup.check())["items"]
    assert [item for item in found if item["level"] == "error"] == []
    assert any(item["level"] == "good" for item in found)

    progress = await server.undo()
    assert progress["error"] is None and progress["notes"] == []
    assert server.guild.channels == channels and server.guild.roles == roles
    after = {key: value for key, value in (await server.plugin.settings.all()).items() if key != "controls"}
    assert after == before
    assert await server.setup.undoable() is None


@pytest.mark.parametrize("name", PLUGINS)
async def test_private_channels_are_private_and_public_ones_are_not_hidden(server, name):
    await server.load(name)
    await server.run()
    module = importlib.import_module(type(server.setup).__module__)
    everyone = server.guild.default_role
    for piece in server.setup.recipe.pieces:
        channel = next((c for c in server.guild.channels if c.name == piece.name), None)
        if channel is None or piece.kind != module.TEXT:
            continue
        rights = channel.permissions_for(everyone)
        assert rights.view_channel is (piece.access != module.STAFF)
        if piece.access != module.STAFF:
            assert rights.send_messages is (piece.access == module.WRITE)
        elif any(row["key"] == "staff" for row in (await server.setup.plan())["rows"]):
            staff = next(p for p in server.setup.recipe.pieces if p.key == "staff")
            assert channel.permissions_for(server.named(staff.name)).view_channel


@pytest.mark.parametrize("name", PAGES)
async def test_endpoints_and_bad_requests(server, name):
    await server.load(name)
    assert (await server.call("GET", "/auto-setup"))[1]["undo"] is None
    status, plan = await server.call("POST", "/auto-setup/plan", {"choices": {}})
    assert status == 200 and len(plan["plan"]) == 64
    for body in ([], {"choices": 1}, {"choices": {"a": 1}}, {"choices": {}}, {"choices": {}, "plan": 5}):
        assert (await server.call("POST", "/auto-setup", body))[0] == 400
    assert (await server.call("POST", "/auto-setup", {"choices": {}, "plan": "old"}))[0] == 409
    assert (await server.call("POST", "/auto-setup/undo", {"delete": "yes"}))[0] == 400
    assert (await server.call("POST", "/auto-setup/undo", {}))[0] == 409
    assert (await server.call("GET", "/auto-setup/check"))[0] == 200
    server.doppler.bot.online.clear()
    assert (await server.call("POST", "/auto-setup/plan", {}))[0] == 503
    assert (await server.call("GET", "/auto-setup"))[1]["connected"] is False
    server.doppler.bot.online.set()


async def test_works_through_the_page(server):
    await server.load("starboard")
    _, plan = await server.call("POST", "/auto-setup/plan", {})
    status, progress = await server.call("POST", "/auto-setup", {"choices": {}, "plan": plan["plan"]})
    assert status == 200 and progress["running"]
    assert (await server.call("POST", "/auto-setup", {"choices": {}, "plan": plan["plan"]}))[0] == 409
    await server.setup.task
    _, state = await server.call("GET", "/auto-setup")
    assert state["undo"]["created"] == ["#starboard"] and not state["progress"]["running"]
    assert "Starboard" in server.named("starboard").messages[0].embed.title


async def test_untrusted_source_still_loads(server):
    server.doppler.set_trusted(False)
    await server.load("tickets")
    assert (await server.call("GET", "/auto-setup"))[0] == 404


async def test_existing_ticket_channel_gets_the_right_permissions_and_undo_puts_them_back(server):
    """Members may read and press the button, but not write, also where a role of theirs could."""
    everyone, me = server.guild.default_role, server.guild.me
    support, staff = server.add("help"), server.guild.role("Support")
    member, mods = server.guild.role("Member"), server.guild.role(
        "Mods", permissions=discord.Permissions(manage_messages=True).value)
    write = discord.PermissionOverwrite(view_channel=True, send_messages=True)
    support.permissions = before = {member: write, mods: write}
    before = dict(before)
    await server.load("tickets")
    plan = await server.setup.plan({"channel": str(support.id)})
    assert server.value(plan, "staff") == str(staff.id), "a role with the same name is offered first"
    step = next(step for step in plan["steps"] if "Change the permissions of #help" in step)
    assert "@everyone: deny Send Messages" in step and "@Member: no longer decide about Send Messages" in step
    assert "@Mods" not in step and support.permissions == before, "nothing changes yet"
    await server.run({"channel": str(support.id), "log": "none"})
    for who in (everyone, member):
        right = support.permissions_for(who)
        assert right.view_channel and not right.send_messages and not right.create_public_threads
        assert right.send_messages_in_threads, "members answer in their ticket"
    assert support.permissions_for(mods).send_messages and support.permissions_for(me).send_messages
    assert len(support.messages) == 1 and [channel.name for channel in server.guild.channels] == ["help"]
    assert await server.plugin.settings.get("ticket_channel_id") == support.id
    assert all(step.startswith("Use ") for step in (await server.setup.plan({"log": "none"}))["steps"])
    assert (await server.setup.undoable())["permissions"] == ["#help"]
    assert (await server.undo())["notes"] == []
    assert support in server.guild.channels and staff in server.guild.roles and support.messages == []
    assert support.permissions == before and await server.plugin.settings.get("ticket_channel_id") == 0


async def test_existing_channel_can_keep_its_permissions(server):
    support = server.add("help")
    await server.load("tickets")
    await server.run({"channel": str(support.id)}, {"channel": {"set": False}})
    assert support.permissions == {}
    plan = await server.setup.plan()
    assert "Use #help as it is." in plan["steps"] or plan["steps"] == [], "and that is remembered"


async def test_channels_for_news_keep_their_permissions_unless_asked(server):
    general = server.add("general")
    await server.load("levels")
    plan = await server.setup.plan({"channel": str(general.id)})
    assert "Use #general as it is." in plan["steps"]
    await server.run({"channel": str(general.id)}, {"channel": {"set": True}})
    assert not general.permissions_for(server.guild.default_role).send_messages


async def test_everything_new_can_be_customised(server):
    helper, guests = server.guild.role("Helper"), server.guild.role("Guests")
    await server.load("tickets")
    details = {
        "staff": {"name": "Help Team", "colour": "#57F287", "hoist": True, "mentionable": True},
        "channel": {"name": "#Get Help", "topic": "Ask us", "slow": 30, "rights": {
            "members": {"react": -1}, str(helper.id): {"view": 1, "send": 1}, str(guests.id): {"view": -1}}},
        "log": {"rights": {str(helper.id): {"view": 1}}},
        "place": {"name": "Help desk"},
    }
    plan = await server.setup.plan({"place": "new"}, details)
    text = " ".join(plan["steps"])
    assert "#get-help" in text and "@Help Team" in text and "Create the category Help desk." in text
    assert "@Helper: yes to see the channel, write messages." in text and "Slow mode of 30 seconds" in text
    assert "Only @Help Team, @Helper and administrators can see it" in text
    assert (await server.run({"place": "new"}, details))["error"] is None
    role, channel, log = (server.named(name) for name in ("Help Team", "get-help", "ticket-log"))
    assert role.hoist and role.mentionable and role._colour == 0x57F287 and role.permissions.value == 0
    assert channel.category is log.category is server.named("Help desk")
    assert channel.topic == "Ask us" and channel.slow == 30
    everyone = channel.permissions_for(server.guild.default_role)
    assert everyone.view_channel and not (everyone.send_messages or everyone.add_reactions)
    assert channel.permissions_for(helper).send_messages and not channel.permissions_for(guests).view_channel
    assert log.permissions_for(helper).view_channel and log.permissions_for(role).view_channel
    assert not log.permissions_for(guests).view_channel
    again = await server.setup.plan()
    assert all(step.startswith("Use ") for step in again["steps"]), again["steps"]
    row = next(row for row in again["rows"] if row["key"] == "channel")
    assert row["details"]["rights"][str(helper.id)] == {"view": 1, "send": 1}, "the choice is remembered"
    channel.permissions.pop(helper)
    found = await server.setup.check()
    assert any("@Helper cannot write messages in #get-help" in item["text"] for item in found["items"])
    await server.run(found["choices"], found["fixes"])
    assert channel.permissions_for(helper).send_messages
    await server.undo()
    assert server.guild.channels == []


@pytest.mark.parametrize("details", [
    {"channel": {"name": 5}}, {"channel": {"name": "x" * 101}}, {"channel": {"slow": 7}}, {"channel": {"slow": True}},
    {"channel": {"rights": []}}, {"channel": {"rights": {"members": {"fly": 1}}}},
    {"channel": {"rights": {"members": {"send": 2}}}}, {"channel": {"rights": {"members": {"send": True}}}},
    {"channel": {"rights": {"12": {"send": 1}}}}, {"channel": {"rights": {"nobody": {"send": 1}}}},
    {"staff": {"colour": "red"}}, {"staff": {"hoist": 1}}, {"staff": {"name": "@everyone"}}, {"channel": 5}, [],
])
async def test_nonsense_in_the_details_is_refused(server, details):
    await server.load("tickets")
    status, body = await server.call("POST", "/auto-setup/plan", {"details": details})
    assert status in (400, 409) and body["message"]
    assert server.guild.channels == []


async def test_check_offers_to_fix_permissions(server):
    everyone, me = server.guild.default_role, server.guild.me
    await server.load("tickets")
    await server.run()
    support, log, staff = (server.named(name) for name in ("support", "ticket-log", "Support"))
    log.permissions = {everyone: discord.PermissionOverwrite(view_channel=True), me: log.permissions[me]}
    support.permissions = {}
    found = (await server.call("GET", "/auto-setup/check"))[1]
    assert set(found["fixes"]) == {"channel", "log"}
    _, plan = await server.call("POST", "/auto-setup/plan", {"choices": found["choices"], "details": found["fixes"]})
    assert sum("Change the permissions" in step for step in plan["steps"]) == 2
    await server.run(found["choices"], found["fixes"])
    assert not log.permissions_for(everyone).view_channel and log.permissions_for(staff).view_channel
    assert not support.permissions_for(everyone).send_messages
    found = await server.setup.check()
    assert found["fixes"] == {} and not [item for item in found["items"] if item["level"] == "error"]


async def test_undo_leaves_permissions_that_somebody_changed_since(server):
    support, mine = server.add("help"), discord.PermissionOverwrite(send_messages=True)
    await server.load("tickets")
    await server.run({"channel": str(support.id)})
    support.permissions[server.guild.default_role] = mine
    assert any("#help stay as they are" in note for note in (await server.undo())["notes"])
    assert support.permissions[server.guild.default_role] is mine


async def test_channel_where_the_bot_may_not_manage_permissions(server):
    support = server.add("help")
    support.permissions = {server.guild.me: discord.PermissionOverwrite(manage_roles=False)}
    await server.load("tickets")
    plan = await server.setup.plan({"channel": str(support.id)})
    assert not plan["blockers"] and any("Manage Permissions in #help" in text for text in plan["warnings"])
    plan = await server.setup.plan({"channel": str(support.id)}, {"channel": {"set": True}})
    assert any("Manage Permissions in #help" in text for text in plan["blockers"])


async def test_warns_about_choices_that_lock_members_out(server):
    await server.load("tickets")
    plan = await server.setup.plan({}, {"channel": {"rights": {"members": {"threads": -1, "view": -1}}}})
    assert any("write in threads" in text and "see the channel" in text for text in plan["warnings"])
    role = server.guild.role("VIP")
    rights = {"members": {"view": -1}, str(role.id): {"view": 1}}
    assert not (await server.setup.plan({}, {"channel": {"rights": rights}}))["warnings"]


async def test_verifier_posts_its_panel_where_everybody_sees_it(server):
    server.guild.default_role._permissions = 0
    await server.load("verifier")
    progress = await server.run()
    assert progress["error"] is None and "Show what would change" in progress["notes"][0]
    verify, review = server.named("verify"), server.named("verification")
    right = verify.permissions_for(server.guild.default_role)
    assert right.view_channel and not right.send_messages and verify.messages
    assert not review.permissions_for(server.guild.default_role).view_channel
    assert review.permissions_for(server.named("Staff")).view_channel


async def test_a_channel_is_never_taken_just_for_its_name(server):
    server.add("starboard")
    await server.load("starboard")
    assert server.value(await server.setup.plan(), "channel") == "new"


async def test_missing_permissions_stop_it_before_anything_is_made(server):
    await server.load("tickets")
    server.allow("view_channel", "send_messages")
    plan = await server.setup.plan()
    assert "Manage Channels" in plan["blockers"][0] and "Manage Roles" in plan["blockers"][0]
    error = type(server.setup).start
    with pytest.raises(Exception, match="Manage Channels"):
        await error(server.setup, {}, plan["plan"])
    assert server.guild.channels == [] and not server.setup.progress["running"]


async def test_continues_after_discord_refused_something(server):
    await server.load("tickets")
    server.refuse = "ticket-log"
    progress = await server.run()
    assert "did not allow" in progress["error"]
    support = server.named("support")
    server.refuse = None
    plan = await server.setup.plan()
    assert server.value(plan, "channel") == str(support.id), "what exists already is not made twice"
    assert (await server.run())["error"] is None
    assert sorted(channel.name for channel in server.guild.channels) == ["support", "ticket-log"]


async def test_staff_channels_ignore_who_the_category_lets_in(server):
    place, member = server.add("Members", Category), server.guild.role("Member")
    allow = discord.PermissionOverwrite(view_channel=True, send_messages=True)
    place.permissions = {server.guild.default_role: discord.PermissionOverwrite(view_channel=False), member: allow,
                         server.guild.me: discord.PermissionOverwrite(view_channel=True)}
    await server.load("tickets")
    await server.run({"place": str(place.id)})
    support, log = server.named("support"), server.named("ticket-log")
    assert support.category is log.category is place
    assert support.permissions_for(member).view_channel and not support.permissions_for(member).send_messages
    assert not support.permissions_for(server.guild.default_role).view_channel, "a private category stays private"
    assert not log.permissions_for(member).view_channel


@pytest.mark.parametrize("name", ["levels", "invites", "birthdays", "giveaways", "economy", "events", "polls",
                                  "reactionroles", "autorole"])
async def test_next_to_verifier(server, name):
    server.verifier = True
    await server.load(name)
    plan = await server.setup.plan()
    assert any("Verifier is installed" in blocker for blocker in plan["blockers"])
    assert any("Verifier" in item["text"] for item in (await server.setup.check())["items"])
    verified = server.guild.role("Verified")
    plan = await server.setup.plan()
    assert server.value(plan, "wait") == str(verified.id) and not plan["blockers"]
    assert (await server.run())["error"] is None
    piece = next(piece for piece in server.setup.recipe.pieces if piece.key == "wait")
    assert await server.plugin.settings.get(piece.setting) == verified.id
    assert await server.plugin.settings.get(piece.gate[0]) == "role"
    assert [item for item in (await server.setup.check())["items"] if item["level"] == "error"] == []


async def test_members_who_see_nothing_by_default_get_in_through_the_verified_role(server):
    server.verifier = True
    server.guild.default_role._permissions = 0
    verified = server.guild.role("Verified")
    await server.load("levels")
    await server.run()
    channel = server.named("level-ups")
    assert channel.permissions_for(verified).view_channel
    assert not channel.permissions_for(server.guild.default_role).view_channel


async def test_roles_with_staff_permissions_are_never_offered_for_giving(server):
    strong = server.guild.role("Birthday", permissions=discord.Permissions(ban_members=True).value)
    high = server.guild.role("High", position=90)
    await server.load("birthdays")
    plan = await server.setup.plan({"role": str(strong.id)})
    values = {option["value"] for row in plan["rows"] if row["key"] == "role" for option in row["options"]}
    assert not values & {str(strong.id), str(high.id)} and server.value(plan, "role") == "new"


async def test_check_finds_what_somebody_broke(server):
    await server.load("tickets")
    await server.run()
    support, log, staff = (server.named(name) for name in ("support", "ticket-log", "Support"))
    everyone, me = server.guild.default_role, server.guild.me
    log.permissions = {everyone: discord.PermissionOverwrite(view_channel=True)}
    support.permissions = {me: discord.PermissionOverwrite(create_private_threads=False)}
    support.messages.clear()
    texts = {item["text"]: item["level"] for item in (await server.setup.check())["items"]}
    assert texts.get("The bot needs Create Private Threads in #support.") == "error"
    assert any("Everybody can see #ticket-log" in text and level == "error" for text, level in texts.items())
    assert any("Members can write in #support" in text and level == "warning" for text, level in texts.items())
    assert any("gone" in text and level == "error" for text, level in texts.items())
    server.guild.roles.remove(staff)
    texts = {item["text"]: item["level"] for item in (await server.setup.check())["items"]}
    assert any("Support role: what is chosen no longer exists" in text for text in texts)
    assert any("Post the panel" in step for step in (await server.setup.plan())["steps"])


async def test_undo_keeps_what_others_use_or_changed(server):
    await server.load("suggestions")
    await server.run()
    staff, other = server.named("Staff"), server.add("other")
    other.permissions = {staff: discord.PermissionOverwrite(view_channel=True)}
    mine = server.guild.role("Mine")
    await server.plugin.settings.set("staff_role_id", mine.id)
    progress = await server.undo()
    assert staff in server.guild.roles and await server.plugin.settings.get("staff_role_id") == mine.id
    assert any("@Staff was not deleted" in note for note in progress["notes"])
    assert any("somebody changed it since" in note for note in progress["notes"])


async def test_undo_without_deleting(server):
    await server.load("starboard")
    await server.run()
    await server.undo(delete=False)
    assert server.named("starboard") and await server.plugin.settings.get("channel_id") == 0


async def test_memory_survives_a_reload_and_nonsense(server):
    await server.load("starboard")
    await server.run()
    assert await server.doppler.registry.unload("starboard") and await server.doppler.registry.load("starboard")
    server.plugin = server.doppler.registry.loaded["starboard"].instance
    server.setup = server.plugin.auto_setup
    assert (await server.setup.undoable())["created"] == ["#starboard"]
    await server.plugin.settings.set("auto_setup", "{broken")
    assert await server.setup.undoable() is None


async def test_reaction_roles_use_the_roles_of_other_plugins(server):
    events = server.guild.role("Events")
    await server.load("reactionroles")
    await server.run({"games": "none"})
    message = server.named("roles").messages[0]
    assert message.buttons == ["Announcements", "Events", "Giveaways"]
    assert [role.name for role in server.guild.roles].count("Events") == 1
    await server.undo()
    assert events in server.guild.roles and [role.name for role in server.guild.roles][-1] == "Events"


async def test_usual_channel_is_offered_in_the_form(server):
    await server.load("giveaways")
    assert (await server.call("GET", "/options"))[1]["usual"] == {"channel_id": "", "mention": "none"}
    await server.run()
    usual = (await server.call("GET", "/options"))[1]["usual"]
    assert usual == {"channel_id": str(server.named("giveaways").id), "mention": str(server.named("Giveaways").id)}


async def test_rules_that_exist_are_posted_instead_of_ready_made_ones(server):
    await server.load("ruleswriter")
    await server.plugin.service.create("House rules", "friends")
    plan = await server.setup.plan()
    assert 'Post your rules "House rules" in #rules.' in plan["steps"]
    await server.run()
    await server.undo()
    assert [rules.title for rules in await server.plugin.service.all()] == ["House rules"]


@pytest.mark.parametrize("name", ["serverlog", "autorole"])
async def test_command_for_plugins_without_a_page(server, name):
    await server.load(name)
    cog = next(cog for cog in server.doppler.bot.cogs.values() if hasattr(cog, name))
    command = getattr(cog, name).get_command("setup")
    channel = server.add("general")

    async def use(member):
        interaction = fakes.Interaction(member, channel)
        interaction.sent = []

        async def send(content=None, *, embed=None, view=None, **options):
            interaction.sent.append((content, embed, view))
        interaction.followup.send = interaction.response.edit_message = interaction.edit_original_response = send
        await command.callback(cog, interaction)
        return interaction

    async def press(interaction, member, which):
        view = interaction.sent[-1][2]
        button = getattr(view, which)
        try:
            await button.callback(interaction)
        except Exception as error:
            await view.on_error(interaction, error, button)
        return interaction.sent[-1][1].description

    helper = fakes.Member(server.guild, "Kim", manage_guild=True)
    assert "You need the Manage" in await press(await use(helper), helper, "start")
    admin = fakes.Member(server.guild, "Sam", admin=True)
    admin.guild_permissions = discord.Permissions.all()
    shown = await use(admin)
    assert "Create" in shown.sent[-1][1].description
    assert "✅ Everything is set up." in await press(shown, admin, "start")
    assert "✅" in await press(await use(admin), admin, "check")
    assert "✅ The setup is undone." in await press(await use(admin), admin, "undo")
    assert server.guild.channels == [channel]
    json.dumps(await server.setup.status())


async def test_games_can_make_the_counting_channel(server):
    await server.load("games")
    plan = await server.setup.plan({"counting": "new"})
    assert any("Turn on Counting" in step for step in plan["steps"])
    assert (await server.run({"counting": "new"}))["error"] is None
    made, service = server.named("counting"), server.plugin.service
    config = await service.config()
    assert config.counting_channel_id == made.id and "counting" not in config.off
    await service.tick()
    assert len(made.messages) == 1 and made.messages[0].view      # The banner, once.
    assert not any("Counting" in step for step in (await server.setup.plan({}))["steps"])
    await server.undo()
    assert "counting" in (await service.config()).off


async def test_games_get_a_lobby_for_buttons_and_a_category_for_rooms(server):
    await server.load("games")
    assert (await server.run({"lobby": "new", "rooms": "new"}))["error"] is None
    lobby, config = server.named("games"), await server.plugin.service.config()
    category = server.guild.get_channel(config.room_category_id)
    assert isinstance(category, discord.CategoryChannel) and config.lobby_channel_id == lobby.id
    assert lobby.permissions[server.guild.default_role].send_messages is False
    await server.plugin.settings.set("rooms", False)
    assert not any(row["key"] == "rooms" for row in (await server.setup.plan())["rows"])


async def test_games_offers_a_channel_for_wins_only_with_bets(server):
    await server.load("games")
    for gambling in (False, True):
        await server.plugin.settings.set("gambling", gambling)
        assert any(row["key"] == "wins" for row in (await server.setup.plan())["rows"]) is gambling
