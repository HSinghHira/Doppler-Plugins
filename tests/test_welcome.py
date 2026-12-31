import asyncio
import copy
import time
from datetime import timedelta

import discord
import fakes
import pytest
from conftest import ROOT

HOUR = 3600


class Avatar:
    """A profile picture on Discord's servers."""

    data = (ROOT / "welcome" / "assets" / "avatars" / "otis.png").read_bytes()

    def __init__(self, url):
        self.url = url
        self.reads = 0

    def replace(self, *, size, format):
        assert (size, format) == (256, "png")
        return self

    async def read(self):
        self.reads += 1
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


class Member(fakes.Member):
    def __init__(self, guild, name, **options):
        super().__init__(guild, name, **options)
        self.name = name.lower()
        self.display_avatar = Avatar(f"https://cdn.example/{self.id}.png")
        self.inbox, self.closed = [], False

    async def send(self, content, *, allowed_mentions):
        if self.closed:
            raise fakes.forbidden()
        self.inbox.append(content)


class Harness:
    """Drives Welcome through the events, settings and commands people use."""

    def __init__(self, doppler):
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self.doppler = doppler
        self.hello, self.bye = self.guild.channel("hello"), self.guild.channel("bye")
        self.verified = self.guild.role("Verified")
        self.guild.name = "The Den"
        self.guild.member_count = 42
        self.guild.me.bot = True
        self.old = Member(self.guild, "Olli", joined_days=30)
        self.admin = Member(self.guild, "Sam", manage_guild=True, joined_days=30)
        self.guild.me.joined_at = self.old.joined_at
        self.guild.members = [self.guild.me, self.old, self.admin]

    plugin = property(lambda self: self.registry.loaded["welcome"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    greeted = property(lambda self: [message.embed.description for message in self.hello.messages])
    farewells = property(lambda self: [message.embed.description for message in self.bye.messages])

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, getattr(value, "id", value))

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events.get(f"on_{name}", []):
            await listener(*arguments)

    async def join(self, name="Robin", bot=False, pending=False, **options):
        member = Member(self.guild, name, **options)
        member.bot, member.pending = bot, pending
        self.guild.members.append(member)
        await self.event("member_join", member)
        return member

    async def leave(self, member):
        self.guild.members.remove(member)
        await self.event("member_remove", member)

    async def change(self, member, **values):
        before = copy.copy(member)
        for key, value in values.items():
            setattr(member, key, value)
        await self.event("member_update", before, member)

    async def command(self, name, user=None, **arguments):
        cog = self.bot.get_cog("WelcomeCog")
        command = {command.name: command for command in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user or self.admin, self.hello)
        interaction.shown = []

        async def send(content=None, **options):
            interaction.shown.append((content, options))

        interaction.followup.send = send
        interaction.response.send_message = send
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        ((content, options),) = interaction.shown
        assert options["ephemeral"] and options["allowed_mentions"].to_dict() == {"parse": []}
        return options["embed"] if "embed" in options else content


@pytest.fixture
async def welcome(doppler):
    harness = Harness(doppler)
    doppler.install(ROOT / "welcome")
    assert await doppler.registry.load("welcome"), doppler.registry.errors
    # The style that version 1.0.0 had. Image cards are tested in test_welcome_cards.py.
    await harness.set(welcome_channel_id=harness.hello, goodbye_channel_id=harness.bye, style="card")
    return harness


async def test_reloading_leaves_nothing_behind(welcome):
    for _ in range(2):
        background = welcome.plugin._background
        assert await welcome.registry.reload("welcome")
        assert background.done()
        assert [command.name for command in welcome.bot.tree.get_commands()] == ["welcome"]
    old = welcome.service
    await welcome.registry.unload("welcome")
    assert old.stopping and welcome.bot.tree.get_commands() == []
    assert not any(welcome.bot.extra_events.values())


async def test_works_from_an_untrusted_source(welcome):
    welcome.doppler.set_trusted(False)
    assert await welcome.registry.reload("welcome")
    await welcome.join()
    assert len(welcome.greeted) == 1


async def test_failed_setup_can_be_tried_again(welcome):
    await welcome.plugin.ctx.db.execute("PRAGMA user_version = 99")
    assert not await welcome.registry.reload("welcome")
    assert welcome.bot.get_cog("WelcomeCog") is None


async def test_card(welcome):
    await welcome.set(image_url="https://example.com/hi.png", card_color="#ff0000")
    member = await welcome.join()
    (message,) = welcome.hello.messages
    assert message.content == member.mention
    assert message.embed.description == f"Welcome to **The Den**, {member.mention}!"
    assert message.embed.color.value == 0xFF0000
    assert message.embed.thumbnail.url == member.display_avatar.url
    assert message.embed.image.url == "https://example.com/hi.png"
    assert message.allowed_mentions.to_dict() == {"parse": [], "users": [member.id]}

    await welcome.leave(member)
    (message,) = welcome.bye.messages
    assert message.embed.description == "**Robin** has left **The Den**."
    assert message.content is None and message.embed.image.url is None
    assert message.allowed_mentions.to_dict() == {"parse": []}


async def test_plain_text_without_notifying(welcome):
    await welcome.set(style="text", ping=False, welcome_message="{username} {name} {count} {other} @everyone")
    await welcome.join()
    (message,) = welcome.hello.messages
    assert message.content == "robin Robin 42 {other} @everyone" and message.embed is None
    assert message.allowed_mentions.to_dict() == {"parse": []}


async def test_names_cannot_format_link_or_fill_in(welcome):
    await welcome.set(style="text", welcome_message="{name}")
    for name in ("**x** `{server}`", "discord.gg/abc", "https://evil.example/a", "[a](https://b.c)", "@everyone"):
        await welcome.join(name)
    texts = [message.content for message in welcome.hello.messages]
    assert texts[0] == "\\*\\*x\\*\\* \\`{server}\\`"
    assert not any("gg/a" in text or "//" in text or "@everyone" in text for text in texts)
    assert texts[3].startswith("\\[")


async def test_bots_are_ignored(welcome):
    await welcome.leave(await welcome.join("Helper", bot=True))
    await welcome.service.catch_up()
    assert welcome.greeted == welcome.farewells == []


async def test_private_message(welcome):
    await welcome.set(welcome_channel_id=0, dm_message="Hi {name}, read <#5>")
    assert (await welcome.join()).inbox == ["Hi Robin, read <#5>"]
    closed = Member(welcome.guild, "Kim")
    closed.closed = True
    welcome.guild.members.append(closed)
    await welcome.event("member_join", closed)
    assert await welcome.store.waiting() == 0 and welcome.greeted == []


async def test_rules_have_to_be_accepted_first(welcome):
    member = await welcome.join(pending=True)
    await welcome.service.catch_up()
    assert welcome.greeted == []
    await welcome.change(member, pending=False)
    assert len(welcome.greeted) == 1


async def test_waits_for_a_role(welcome):
    await welcome.set(welcome_when="role", wait_role_id=welcome.verified)
    member = await welcome.join()
    await welcome.service.catch_up()
    assert welcome.greeted == []
    await welcome.change(member, roles=[welcome.verified])
    assert len(welcome.greeted) == 1
    # Losing the role and getting it back is not a second arrival.
    await welcome.change(member, roles=[])
    await welcome.change(member, roles=[welcome.verified])
    assert len(welcome.greeted) == 1
    await welcome.leave(member)
    assert len(welcome.farewells) == 1


async def test_whoever_never_got_in_is_not_announced(welcome):
    await welcome.set(welcome_when="role", wait_role_id=welcome.verified)
    await welcome.leave(await welcome.join())
    await welcome.leave(welcome.old)  # Here before the plugin, without the role.
    assert welcome.greeted == welcome.farewells == []
    assert await welcome.store.all() == {}


async def test_existing_members_are_not_welcomed_when_they_all_get_the_role(welcome):
    await welcome.set(welcome_when="role", wait_role_id=welcome.verified)
    await welcome.change(welcome.old, roles=[welcome.verified])
    await welcome.service.catch_up()
    assert welcome.greeted == []
    await welcome.leave(welcome.old)
    assert len(welcome.farewells) == 1


@pytest.mark.parametrize("wait_for", ["none", "deleted", "everyone"])
async def test_a_wrong_role_to_wait_for(welcome, wait_for):
    role_id = {"none": 0, "deleted": 5, "everyone": welcome.guild.id}[wait_for]
    await welcome.set(welcome_when="role", wait_role_id=role_id)
    await welcome.join(roles=[welcome.guild.everyone])
    await welcome.service.catch_up()
    assert welcome.greeted == []
    assert "nobody is welcomed" in await welcome.command("status")


async def test_together_with_verifier(welcome):
    welcome.doppler.install(ROOT / "verifier")
    assert "Verifier is installed" in await welcome.command("status")
    assert await welcome.registry.load("verifier"), welcome.registry.errors
    verifier = welcome.registry.loaded["verifier"].instance
    await verifier.settings.set("verified_role_id", welcome.verified.id)
    await verifier.settings.set("check", "button")
    welcome.guild.me.roles = [welcome.guild.role("Doppler", position=5)]
    welcome.guild.me.guild_permissions = discord.Permissions(manage_roles=True)
    await welcome.set(welcome_when="role", wait_role_id=welcome.verified, welcome_message="{name}")
    assert "Verifier" not in await welcome.command("status")

    member = await welcome.join()
    held = await welcome.join("New", age_days=1)
    assert welcome.greeted == []
    for somebody in (member, held):
        before = copy.copy(somebody)
        before.roles = list(somebody.roles)
        await verifier.service.begin(somebody)
        await welcome.event("member_update", before, somebody)
    await welcome.leave(held)
    assert welcome.greeted == ["Robin"] and welcome.farewells == []


async def test_rejoining_is_welcomed_again(welcome):
    member = await welcome.join()
    await welcome.leave(member)
    welcome.guild.members.append(member)
    await welcome.event("member_join", member)
    assert len(welcome.greeted) == 2


async def test_catches_up_after_being_away(welcome):
    await welcome.set(welcome_message="{name}")
    gone = await welcome.join("Gone")
    await welcome.registry.unload("welcome")
    await welcome.leave(gone)
    missed = await welcome.join("Missed")
    welcome.bot.online.clear()
    assert await welcome.registry.load("welcome")
    assert "still connecting" in await welcome.command("status")
    welcome.bot.online.set()
    for _ in range(200):
        await asyncio.sleep(0.01)
        if gone.id not in await welcome.store.all():
            break
    assert list(await welcome.store.all()) == [missed.id]
    assert welcome.greeted == ["Gone", "Missed"] and welcome.farewells == []


@pytest.mark.parametrize("hours, count", [(2, 1), (30, 0)])
async def test_nobody_is_welcomed_long_after_the_fact(welcome, hours, count):
    then = int(time.time()) - hours * HOUR
    # Verified while the plugin was off, since `then`.
    await welcome.set(welcome_when="role", wait_role_id=welcome.verified)
    member = await welcome.join()
    member.joined_at = discord.utils.utcnow().replace(year=2020)
    await welcome.store.start(member.id, int(member.joined_at.timestamp()))
    await welcome.store.seen(then)
    member.roles = [welcome.verified]
    # Joined while it was off.
    await welcome.plugin.ctx.db.execute("UPDATE plugin SET installed_at = ?", (then - HOUR,))
    late = Member(welcome.guild, "Late", roles=[welcome.verified])
    late.joined_at = discord.utils.utcnow() - timedelta(hours=hours)
    welcome.guild.members.append(late)
    await welcome.service.catch_up()
    assert len(welcome.greeted) == 2 * count
    assert await welcome.store.waiting() == 0


async def test_choosing_a_channel_later_does_not_welcome_everybody(welcome):
    await welcome.set(welcome_channel_id=0, goodbye_channel_id=0)
    member = await welcome.join()
    assert "Nothing is posted yet" in await welcome.command("status")
    await welcome.set(welcome_channel_id=welcome.hello, goodbye_channel_id=welcome.bye)
    await welcome.service.catch_up()
    assert welcome.greeted == []
    await welcome.leave(member)
    assert len(welcome.farewells) == 1


async def test_failures_are_tried_again(welcome):
    welcome.hello.send_error = fakes.forbidden()
    await welcome.join()
    await welcome.service.catch_up()
    status = await welcome.command("status")
    assert "did not allow" in status and "not welcomed yet:** 1" in status
    welcome.hello.send_error = None
    await welcome.service.catch_up()
    await welcome.service.catch_up()
    assert len(welcome.greeted) == 1 and "⚠️" not in await welcome.command("status")


async def test_a_raid_does_not_flood_the_channel(welcome):
    members = [await welcome.join(f"Raider {number}") for number in range(15)]
    await welcome.service.catch_up()
    assert len(welcome.greeted) == 10 and await welcome.store.waiting() == 5
    # Those who are gone before their turn were never here.
    for member in members[10:14]:
        await welcome.leave(member)
    assert welcome.farewells == []
    welcome.service.welcomes._taken.clear()
    await welcome.service.catch_up()
    assert len(welcome.greeted) == 11
    for member in [*members[:10], members[14]]:
        await welcome.leave(member)
    assert len(welcome.farewells) == 10


async def test_simultaneous_events_welcome_once(welcome):
    member = Member(welcome.guild, "Robin")
    welcome.guild.members.append(member)
    before = copy.copy(member)
    before.pending = True
    await asyncio.gather(
        welcome.event("member_join", member), welcome.event("member_update", before, member),
        welcome.service.catch_up(),
    )
    assert len(welcome.greeted) == 1


@pytest.mark.parametrize("problem, text", [
    ("gone", "no longer exists"), ("kind", "normal text channel"), ("permission", "missing: Embed Links"),
    ("empty", "message is empty"), ("long", "longer than 2000"), ("color", "card's colour"), ("image", "https://"),
])
async def test_status_names_problems(welcome, problem, text):
    if problem == "gone":
        await welcome.set(welcome_channel_id=5)
    elif problem == "kind":
        thread = fakes.Thread(welcome.hello, "x", discord.ChannelType.private_thread, False)
        welcome.guild.channels.append(thread)
        await welcome.set(welcome_channel_id=thread)
    elif problem == "permission":
        welcome.hello.deny(welcome.guild.me, "embed_links")
    elif problem == "empty":
        await welcome.set(welcome_message=" ")
    elif problem == "long":
        await welcome.set(welcome_message="x" * 2500)
    elif problem == "color":
        await welcome.set(card_color="red")
    else:
        await welcome.set(image_url="http://[oops")
    assert text in await welcome.command("status")
    await welcome.join()
    posted = problem in ("long", "color", "image")
    assert len(welcome.greeted) == posted
    if posted:
        assert len(welcome.greeted[0]) <= 2000


async def test_preview(welcome):
    shown = await welcome.command("preview")
    assert welcome.admin.mention in shown.description
    assert "**Sam** has left" in (await welcome.command("preview", message="goodbye")).description
    assert "empty" in await welcome.command("preview", message="private")
    await welcome.set(dm_message="Hi {name}")
    assert await welcome.command("preview", message="private") == "Hi Sam"
    assert "from the list" in await welcome.command("preview", message="other")
    assert welcome.greeted == welcome.farewells == welcome.admin.inbox == []


async def test_commands_need_manage_server(welcome):
    for name in ("status", "preview"):
        assert "Manage Server" in await welcome.command(name, user=welcome.old)
    assert welcome.bot.tree.get_command("welcome").default_permissions.manage_guild
