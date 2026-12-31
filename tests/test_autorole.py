import asyncio
import copy

import discord
import fakes
import pytest
from conftest import ROOT


class Harness:
    """Drives Auto Role through the events, settings and commands people use."""

    def __init__(self, doppler):
        self.doppler, self.bot, self.guild, self.registry = doppler, doppler.bot, doppler.guild, doppler.registry
        self.channel = self.guild.channel("general")
        self.role = self.guild.role("Member")
        self.second = self.guild.role("News")
        self.verified = self.guild.role("Verified")
        self.bots = self.guild.role("Bots")
        self.guild.me.roles = [self.guild.role("Doppler", position=5)]
        self.guild.me.guild_permissions = discord.Permissions(manage_roles=True)
        self.guild.me.bot = True
        self.guild.me.joined_at -= discord.utils.utcnow() - self.guild.me.created_at
        self.old = fakes.Member(self.guild, "Olli", joined_days=30)
        self.admin = fakes.Member(self.guild, "Sam", manage_guild=True, joined_days=30)
        self.guild.members = [self.guild.me, self.old, self.admin]

    plugin = property(lambda self: self.registry.loaded["autorole"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value.id if isinstance(value, discord.Role) else value)

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events.get(f"on_{name}", []):
            await listener(*arguments)

    async def join(self, name="Robin", bot=False, pending=False, **options):
        member = fakes.Member(self.guild, name, **options)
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
        cog = self.bot.get_cog("AutoRoleCog")
        command = {command.name: command for command in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user or self.admin, self.channel)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


@pytest.fixture
async def autorole(doppler):
    harness = Harness(doppler)
    doppler.install(ROOT / "autorole")
    assert await doppler.registry.load("autorole"), doppler.registry.errors
    await harness.set(role_1_id=harness.role, bot_role_id=harness.bots)
    return harness


async def test_reloading_leaves_nothing_behind(autorole):
    for _ in range(2):
        background = autorole.plugin._background
        assert await autorole.registry.reload("autorole")
        assert background.done()
        assert [command.name for command in autorole.bot.tree.get_commands()] == ["autorole"]
    old = autorole.service
    await autorole.registry.unload("autorole")
    assert old.stopping and autorole.bot.tree.get_commands() == []
    assert not any(autorole.bot.extra_events.values())


async def test_works_from_an_untrusted_source(autorole):
    autorole.doppler.set_trusted(False)
    assert await autorole.registry.reload("autorole")
    assert (await autorole.join()).roles == [autorole.role]


async def test_failed_setup_can_be_tried_again(autorole):
    await autorole.plugin.ctx.db.execute("PRAGMA user_version = 99")
    assert not await autorole.registry.reload("autorole")
    assert autorole.bot.get_cog("AutoRoleCog") is None


async def test_members_and_bots_get_their_own_roles(autorole):
    await autorole.set(role_2_id=autorole.second, role_3_id=autorole.role)
    assert (await autorole.join()).roles == [autorole.role, autorole.second]
    assert (await autorole.join("Helper", bot=True)).roles == [autorole.bots]
    await autorole.service.catch_up()
    assert autorole.old.roles == [] and autorole.guild.me.roles[0].name == "Doppler"
    assert await autorole.store.waiting() == 0


async def test_rules_have_to_be_accepted_first(autorole):
    member = await autorole.join(pending=True)
    await autorole.service.catch_up()
    assert member.roles == []
    await autorole.change(member, pending=False)
    assert member.roles == [autorole.role]


async def test_waits_for_a_role(autorole):
    await autorole.set(give_when="role", wait_role_id=autorole.verified)
    member = await autorole.join()
    await autorole.service.catch_up()
    assert member.roles == []
    await autorole.change(member, roles=[autorole.verified])
    assert member.roles == [autorole.verified, autorole.role]
    # Also for somebody who was here before the plugin.
    await autorole.change(autorole.old, roles=[autorole.verified])
    assert autorole.role in autorole.old.roles


@pytest.mark.parametrize("wait_for", ["none", "deleted", "everyone", "itself"])
async def test_a_wrong_role_to_wait_for_lets_nobody_in(autorole, wait_for):
    role_id = {"none": 0, "deleted": 5, "everyone": autorole.guild.id, "itself": autorole.role.id}[wait_for]
    await autorole.set(give_when="role", wait_role_id=role_id, role_2_id=autorole.second)
    member = await autorole.join(roles=[autorole.guild.everyone])
    await autorole.change(member, roles=[autorole.guild.everyone, autorole.verified])
    await autorole.service.catch_up()
    assert autorole.second not in member.roles and autorole.role not in member.roles
    assert "⚠️" in await autorole.command("status")


async def test_verifier_is_never_bypassed_by_accident(autorole):
    autorole.doppler.install(ROOT / "verifier")
    # Not running, as during a reload or after somebody turned it off.
    assert "verifier" not in autorole.registry.loaded
    member = await autorole.join()
    await autorole.service.catch_up()
    assert member.roles == []
    assert "Verifier is installed" in await autorole.command("status")
    assert "Verifier is installed" in await autorole.command("give-all", confirm=True)
    assert autorole.old.roles == []
    assert (await autorole.join("Helper", bot=True)).roles == [autorole.bots]

    await autorole.set(give_when="always")
    await autorole.service.catch_up()
    assert member.roles == [autorole.role]


async def test_together_with_verifier(autorole):
    autorole.doppler.install(ROOT / "verifier")
    assert await autorole.registry.load("verifier"), autorole.registry.errors
    verifier = autorole.registry.loaded["verifier"].instance
    await verifier.settings.set("verified_role_id", autorole.verified.id)
    await verifier.settings.set("check", "button")
    await autorole.set(give_when="role", wait_role_id=autorole.verified)

    member = await autorole.join()
    held = await autorole.join("New", age_days=1)
    for somebody in (member, held):
        before = copy.copy(somebody)
        before.roles = list(somebody.roles)
        await verifier.service.begin(somebody)
        await autorole.event("member_update", before, somebody)
    await autorole.service.catch_up()
    assert member.roles == [autorole.verified, autorole.role]
    assert held.roles == []


async def test_staff_can_take_a_role_away(autorole):
    await autorole.set(role_2_id=5)  # Never completes, so the member stays on the list.
    member = await autorole.join()
    assert member.roles == [autorole.role] and await autorole.store.waiting() == 1
    member.roles = []
    await autorole.service.catch_up()
    assert member.roles == []


async def test_rejoining_starts_over(autorole):
    member = await autorole.join()
    await autorole.leave(member)
    assert await autorole.store.all() == {}
    member.roles = []
    autorole.guild.members.append(member)
    await autorole.event("member_join", member)
    assert member.roles == [autorole.role]


async def test_catches_up_after_being_away(autorole):
    gone = await autorole.join("Gone")
    await autorole.registry.unload("autorole")
    await autorole.leave(gone)
    missed = await autorole.join("Missed")
    assert missed.roles == []
    autorole.bot.online.clear()
    assert await autorole.registry.load("autorole")
    assert "still connecting" in await autorole.command("status")
    autorole.bot.online.set()
    for _ in range(200):
        await asyncio.sleep(0.01)
        if gone.id not in await autorole.store.all():
            break
    assert list(await autorole.store.all()) == [missed.id] and missed.roles == [autorole.role]
    assert autorole.old.roles == []


async def test_failures_are_tried_again(autorole):
    member = fakes.Member(autorole.guild, "Robin")
    autorole.guild.members.append(member)
    member.role_error = fakes.forbidden()
    await autorole.event("member_join", member)
    await autorole.service.catch_up()
    assert member.roles == [] and await autorole.store.waiting() == 1
    member.role_error = None
    await autorole.service.catch_up()
    assert member.roles == [autorole.role] and await autorole.store.waiting() == 0


@pytest.mark.parametrize("problem, text", [
    ("staff", "staff permissions: Ban Members"), ("high", "above @Member"), ("managed", "managed"),
    ("permission", "Manage Roles"), ("gone", "no longer exists"), ("everyone", "@everyone cannot"),
])
async def test_unsafe_or_impossible_roles_are_not_given(autorole, problem, text):
    if problem == "staff":
        autorole.role._permissions = discord.Permissions(ban_members=True).value
    elif problem == "high":
        autorole.role.position = 9
    elif problem == "managed":
        autorole.role.managed = True
    elif problem == "permission":
        autorole.guild.me.guild_permissions = discord.Permissions.none()
    elif problem == "gone":
        autorole.guild.roles.remove(autorole.role)
    else:
        await autorole.set(role_1_id=autorole.guild.everyone)
    member = await autorole.join()
    assert member.roles == []
    assert text in await autorole.command("status")
    assert "Nobody is missing" in await autorole.command("give-all", confirm=True)
    assert autorole.old.roles == []


async def test_give_all(autorole):
    pending = await autorole.join(pending=True)
    assert "2 members" in await autorole.command("give-all")
    assert autorole.old.roles == []

    answers = await asyncio.gather(*(autorole.command("give-all", confirm=True) for _ in range(2)))
    assert sorted(answer[0] for answer in answers) == ["✅", "❌"]
    await asyncio.wait_for(autorole.service._give_all, 5)
    assert autorole.old.roles == autorole.admin.roles == [autorole.role] and pending.roles == []
    assert "finished, 2 of 2" in await autorole.command("status")
    assert "Nobody is missing" in await autorole.command("give-all")


async def test_give_all_stops_when_discord_refuses(autorole):
    autorole.old.role_error = fakes.forbidden()
    await autorole.command("give-all", confirm=True)
    await asyncio.wait_for(autorole.service._give_all, 5)
    status = await autorole.command("status")
    assert "stopped, 0 of 2" in status and "did not allow me" in status
    assert autorole.admin.roles == []


async def test_commands_need_manage_server(autorole):
    for name in ("status", "give-all"):
        assert "Manage Server" in await autorole.command(name, user=autorole.old)
    assert autorole.bot.tree.get_command("autorole").default_permissions.manage_guild


async def test_nothing_chosen(autorole):
    await autorole.set(role_1_id=0, bot_role_id=0)
    member = await autorole.join()
    assert "Nothing is given yet" in await autorole.command("status")
    assert "Choose a role" in await autorole.command("give-all")
    await autorole.set(role_1_id=autorole.role)
    await autorole.service.catch_up()
    assert member.roles == [autorole.role]


async def test_newcomers_are_remembered_across_a_restart(autorole):
    await autorole.set(role_1_id=0)
    member = await autorole.join()
    assert await autorole.registry.reload("autorole")
    assert await autorole.store.waiting() == 1
    await autorole.set(role_1_id=autorole.role)
    await autorole.service.catch_up()
    assert member.roles == [autorole.role]
