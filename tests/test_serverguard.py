"""Server Guard: the trap channel, the limits for staff, releasing accounts and the page."""

import asyncio
import json
import time
from datetime import timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
import test_serverlog as real
from conftest import ROOT

from dopplerbot.plugins import endpoints

Action = discord.AuditLogAction
STAFF = discord.Permissions(ban_members=True, kick_members=True, manage_channels=True).value


class Role(fakes.Role):
    error = None

    async def edit(self, *, permissions, reason):
        if self.error:
            raise self.error
        self._permissions = permissions.value


class Member(fakes.Member):
    dm_error = None

    def __init__(self, guild, name, roles=(), bot=False):
        super().__init__(guild, name, roles=[guild.default_role, *roles])
        self.name, self.bot = name.lower(), bot
        self.timed_out, self.private, self.edits, self.order = None, [], 0, []
        guild.members.append(self)

    async def timeout(self, length, *, reason):
        await asyncio.sleep(0)
        if self.role_error or any(role.permissions.administrator for role in self.roles):
            raise fakes.forbidden()
        self.timed_out = length
        self.order.append("timeout")

    async def edit(self, *, roles, reason):
        await asyncio.sleep(0)
        if self.role_error:
            raise self.role_error
        assert self.guild.default_role not in roles
        top = self.guild.me.top_role
        assert all(role < top for role in set(self.roles) ^ set(roles) if not role.is_default())
        self.edits += 1
        self.roles = [self.guild.default_role, *roles]

    async def send(self, content, *, embed=None, allowed_mentions):
        if self.dm_error:
            raise self.dm_error
        assert allowed_mentions.to_dict() == {"parse": []}
        self.private.append((content, embed))
        self.order.append("message")


class Channel(fakes.TextChannel):
    async def delete_messages(self, messages, *, reason):
        assert 0 < len(messages) <= 100
        if "manage_messages" in self.denied.get(self.guild.me.id, ()):
            raise fakes.forbidden()
        ids = {message.id for message in messages}
        self.messages = [message for message in self.messages if message.id not in ids]

    def get_partial_message(self, message_id):
        channel, partial = self, super().get_partial_message(message_id)

        async def edit(*, embed, view):
            message = await channel.fetch_message(message_id)
            message.embed, message.buttons = embed, fakes._labels(view)

        partial.edit = edit
        return partial


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self.http, self.bot, self.guild = doppler, http, doppler.bot, doppler.guild
        guild = self.guild
        guild.name = "Testing"
        guild.ban, guild.unban = self.ban, self.unban
        self.bans, self.calls, self.ban_error, self.unban_error = set(), [], None, None
        self.bot.get_user = lambda user_id: None
        guild.default_role._permissions = discord.Permissions(view_channel=True, send_messages=True).value
        guild.me.roles = [guild.default_role, self.role("Doppler", 50)]
        guild.me.bot = True
        guild.me.guild_permissions = discord.Permissions(
            manage_roles=True, moderate_members=True, ban_members=True, manage_messages=True, view_audit_log=True,
            manage_channels=True, send_messages=True, embed_links=True, view_channel=True)
        guild.members = [guild.me]
        self.alerts, self.trap, self.general, self.memes = (
            self.channel(name) for name in ("alerts", "trap", "general", "memes"))
        self.alerts.deny(guild.default_role, "view_channel")
        self.moderator, self.fan = self.role("Moderator", 20, STAFF), self.role("Fan", 2)
        self.owner = Member(guild, "Olive")
        guild.owner_id = self.owner.id
        self.robin = Member(guild, "Robin", [self.fan])
        self.alex = Member(guild, "Alex", [self.moderator, self.fan])
        self.sam = Member(guild, "Sam", [self.role("Admin", 30, 8)])
        self.sam.guild_permissions = discord.Permissions.all()

    plugin = property(lambda self: self.doppler.registry.loaded["serverguard"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    def role(self, name, position, permissions=0):
        role = Role(self.guild, name, position=position, permissions=permissions)
        self.guild.roles.append(role)
        return role

    def channel(self, name):
        self.guild.channels.append(Channel(self.guild, name))
        return self.guild.channels[-1]

    async def ban(self, user, *, reason, delete_message_seconds):
        if self.ban_error:
            raise self.ban_error
        self.bans.add(user.id)
        self.calls.append(("ban", user.id, delete_message_seconds))

    async def unban(self, user, *, reason):
        if self.unban_error:
            raise self.unban_error
        if user.id not in self.bans:
            raise fakes.not_found()
        self.bans.remove(user.id)
        self.calls.append(("unban", user.id))

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events.get(f"on_{name}", []):
            await listener(*arguments)

    def message(self, author, channel, content="free nitro", kind=discord.MessageType.default, webhook=None):
        message = fakes.Message(channel, content)
        message.author, message.guild, message.type, message.webhook_id = author, self.guild, kind, webhook
        channel.messages.append(message)
        return message

    async def write(self, *arguments, **options):
        message = self.message(*arguments, **options)
        await self.event("message", message)
        return message

    async def audit(self, user, action=Action.channel_delete, name="general", amount=None, target=None):
        await self.event("audit_log_entry_create", SimpleNamespace(
            guild=self.guild, action=action, user_id=user.id, target=target or SimpleNamespace(id=5),
            before=SimpleNamespace(name=name), after=SimpleNamespace(name=name),
            extra=SimpleNamespace(members_removed=amount)))

    async def delete(self, user, times=4):
        for number in range(times):
            await self.audit(user, name=f"room-{number}")

    async def settled(self):
        while tasks := [*self.service._updates.values()]:
            await asyncio.gather(*tasks)

    async def last(self):
        return (await self.store.page("all", 0, 1))[0]

    async def press(self, user, number=None):
        interaction = fakes.Interaction(user, self.alerts)
        number = number or (await self.last())["id"]
        interaction.type, interaction.data = discord.InteractionType.component, {
            "custom_id": f"serverguard:release:{number}"}
        await self.event("interaction", interaction)
        return interaction.last

    async def command(self, name, user, **arguments):
        cog = self.bot.get_cog("GuardCog")
        command = {command.qualified_name: command for command in cog.walk_app_commands()}[f"guard {name}"]
        interaction = fakes.Interaction(user, self.general)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last

    async def call(self, method, path, body=None):
        async with self.http.request(method, f"/serverguard{path}", json=body) as response:
            return response.status, await response.json()


@pytest.fixture
async def guard(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "serverguard")
    assert await doppler.registry.load("serverguard"), doppler.registry.errors
    await harness.set(log_channel_id=harness.alerts.id, trap_channel_id=harness.trap.id)
    harness.service.settle = 0.01
    yield harness


def fields(message):
    return {field.name: field.value for field in message.embed.fields}


# ----------------------------------------------------------------- trap channel


async def test_trap_times_out_and_deletes_everywhere(guard):
    await guard.write(guard.robin, guard.general)
    await guard.write(guard.robin, guard.memes)
    kept = await guard.write(guard.sam, guard.general, "hello")
    await guard.write(guard.robin, guard.trap, "free `nitro` @everyone")
    assert guard.robin.timed_out == timedelta(days=7)
    assert guard.general.messages == [kept] and not guard.memes.messages and not guard.trap.messages
    assert guard.fan in guard.robin.roles
    (alert,) = guard.alerts.messages
    assert fields(alert)["Messages deleted"] == "3" and alert.buttons == ["End the timeout"]
    assert fields(alert)["Their message"].count("`") == 6, "nothing breaks out of the code block"
    assert "**Testing**" in guard.robin.private[0][0]
    assert guard.robin.order == ["timeout", "message"]
    # What was on its way already is deleted too, without another alert.
    await guard.write(guard.robin, guard.general)
    await guard.write(guard.robin, guard.trap)
    assert guard.general.messages == [kept] and not guard.trap.messages and len(guard.alerts.messages) == 1


async def test_two_messages_at_once_catch_once(guard):
    await asyncio.gather(*(guard.write(guard.robin, guard.trap) for _ in range(4)))
    assert len(guard.alerts.messages) == 1 and not guard.trap.messages


async def test_trap_leaves_others_alone(guard):
    guard.guild.me.bot = True
    bot = Member(guard.guild, "Helper", bot=True)
    await guard.service.trust(guard.sam.id, True)
    await guard.write(guard.owner, guard.trap)
    await guard.write(guard.sam, guard.trap)
    await guard.write(bot, guard.trap)
    await guard.write(guard.robin, guard.trap, webhook=5)
    await guard.write(guard.robin, guard.trap, kind=discord.MessageType.pins_add)
    await guard.write(guard.robin, guard.general)
    assert not guard.alerts.messages and guard.robin.timed_out is None and len(guard.trap.messages) == 5


async def test_trap_covers_its_threads(guard):
    thread = fakes.Thread(guard.trap, "x", discord.ChannelType.public_thread, True)
    thread.parent_id = guard.trap.id
    guard.guild.all_threads[thread.id] = thread
    thread.delete_messages = lambda messages, reason: asyncio.sleep(0)
    await guard.write(guard.robin, thread)
    assert guard.robin.timed_out


@pytest.mark.parametrize("action", ["softban", "ban"])
async def test_trap_removes(guard, action):
    await guard.set(trap_action=action, cleanup_minutes=90)
    await guard.write(guard.robin, guard.trap)
    assert guard.calls[0] == ("ban", guard.robin.id, 5400)
    assert (guard.robin.id in guard.bans) is (action == "ban")
    assert guard.robin.private, "told before the ban, because afterwards it is impossible"
    incident = await guard.last()
    assert incident["measure"] == action and bool(incident["saved"]) is (action == "ban")
    if action == "ban":
        assert "Released robin" in await guard.press(guard.sam) and not guard.bans


async def test_failed_unban_is_told_and_can_be_repeated(guard):
    await guard.set(trap_action="softban")
    guard.unban_error = fakes.forbidden()
    await guard.write(guard.robin, guard.trap)
    incident = await guard.last()
    assert incident["measure"] == "ban" and "still banned" in incident["problem"]
    assert "could not be unbanned" in await guard.press(guard.sam)
    guard.unban_error = None
    assert "Released" in await guard.press(guard.sam)


async def test_cleanup_of_zero_deletes_only_the_trap_message(guard):
    await guard.set(trap_action="ban", cleanup_minutes=0)
    await guard.write(guard.robin, guard.general)
    await guard.write(guard.robin, guard.trap)
    assert len(guard.general.messages) == 1 and not guard.trap.messages and guard.calls[0][2] == 0


async def test_staff_in_the_trap_lose_their_roles(guard):
    await guard.set(trap_action="ban")
    await guard.write(guard.sam, guard.trap)
    assert [role.name for role in guard.sam.roles] == ["@everyone"] and guard.sam.timed_out and not guard.calls
    assert guard.alerts.messages[0].buttons == ["Give the roles back"] and guard.owner.private


async def test_what_the_bot_may_not_do_is_said(guard):
    guard.robin.role_error = fakes.forbidden()
    guard.general.deny(guard.guild.me, "manage_messages")
    guard.robin.dm_error = fakes.forbidden()
    await guard.write(guard.robin, guard.general)
    await guard.write(guard.robin, guard.trap)
    incident = await guard.last()
    assert incident["measure"] == "none" and not incident["saved"]
    assert "Timeout Members" in incident["problem"] and "#general" in incident["problem"]
    assert guard.alerts.messages[0].buttons == [] and not guard.trap.messages


async def test_unfit_channels_never_catch(guard):
    guard.guild.rules_channel = guard.trap
    await guard.write(guard.robin, guard.trap)
    assert guard.robin.timed_out is None
    assert "used by Discord itself" in " ".join(await guard.service.problems())
    guard.guild.rules_channel = None
    await guard.set(log_channel_id=guard.trap.id)
    await guard.write(guard.robin, guard.trap)
    assert guard.robin.timed_out is None


# ----------------------------------------------------------------------- staff


async def test_stops_staff_at_the_limit_and_gives_back(guard):
    await guard.set(alert_role_id=guard.fan.id)
    await guard.delete(guard.alex, 3)
    assert guard.moderator in guard.alex.roles and not guard.alerts.messages
    await guard.delete(guard.alex, 1)
    assert guard.alex.roles == [guard.guild.default_role, guard.fan]
    assert guard.alex.timed_out > timedelta(days=27)
    (alert,) = guard.alerts.messages
    assert "4 channels deleted" in alert.embed.description and "#room\\-2" in fields(alert)["What"].replace("-", "\\-")
    assert alert.content == guard.fan.mention and alert.allowed_mentions.roles == [guard.fan]
    assert guard.owner.private[0][1].title == alert.embed.title

    assert "Only administrators" in await guard.press(guard.robin)
    assert "Somebody else" in await guard.press(guard.alex)
    assert "Released alex" in await guard.press(guard.sam)
    assert set(guard.alex.roles) == {guard.guild.default_role, guard.fan, guard.moderator}
    assert guard.alex.timed_out is None and alert.buttons == [] and "✅ Released" in fields(alert)
    assert "released this account already" in await guard.press(guard.sam)
    # It starts from zero again.
    await guard.delete(guard.alex, 3)
    assert guard.moderator in guard.alex.roles


async def test_later_actions_go_into_the_same_alert(guard):
    await guard.delete(guard.alex, 4)
    edits = guard.alex.edits
    await guard.delete(guard.alex, 3)
    await guard.settled()
    (alert,) = guard.alerts.messages
    assert "7 channels deleted" in alert.embed.description and guard.alex.edits == edits
    assert (await guard.last())["details"]["counts"] == {"channels_deleted": 7}
    await guard.delete(guard.alex, 4)
    await guard.settled()
    assert len(guard.alerts.messages) == 1 and "11 channels deleted" in alert.embed.description
    await guard.press(guard.sam)
    assert guard.moderator in guard.alex.roles, "a second attempt must not forget the roles"


async def test_tries_again_when_taking_the_roles_failed(guard):
    guard.alex.role_error = fakes.forbidden()
    await guard.delete(guard.alex, 4)
    incident = await guard.last()
    assert incident["measure"] == "none" and "did not allow" in incident["problem"] and not incident["saved"]
    guard.alex.role_error = None
    await guard.delete(guard.alex, 4)
    incident = await guard.last()
    assert incident["measure"] == "pause" and incident["problem"] == "" and guard.moderator not in guard.alex.roles
    assert len(guard.alerts.messages) == 1


async def test_limits_are_separate_and_can_be_off(guard):
    await guard.set(max_bans=2, max_roles_deleted=0)
    for _ in range(9):
        await guard.audit(guard.alex, Action.role_delete)
    await guard.delete(guard.alex, 3)
    await guard.audit(guard.alex, Action.ban)
    await guard.audit(guard.alex, Action.message_delete)
    assert not guard.alerts.messages
    await guard.audit(guard.alex, Action.ban, target=SimpleNamespace(id=7, name="victim"))
    assert "2 members banned" in guard.alerts.messages[0].embed.description
    assert "victim" in fields(guard.alerts.messages[0])["What"]


async def test_old_actions_do_not_count(guard, monkeypatch):
    await guard.delete(guard.alex, 3)
    now = time.monotonic()
    monkeypatch.setattr("time.monotonic", lambda: now + 601)
    await guard.delete(guard.alex, 3)
    assert not guard.alerts.messages


async def test_pruning_counts_everybody_removed(guard):
    await guard.audit(guard.alex, Action.member_prune, amount=40)
    assert "40 members kicked" in guard.alerts.messages[0].embed.description


async def test_our_own_bot_and_trusted_accounts_have_no_limit(guard):
    await guard.delete(guard.guild.me, 30)
    await guard.service.trust(guard.alex.id, True)
    await guard.delete(guard.alex, 30)
    assert not guard.alerts.messages and guard.moderator in guard.alex.roles


async def test_bans_through_a_command_count_for_who_used_it(guard):
    interaction = fakes.Interaction(guard.alex, guard.general)
    interaction.namespace = [("user", guard.robin), ("reason", "x")]
    for _ in range(10):
        await guard.event("app_command_completion", interaction, SimpleNamespace(qualified_name="warn"))
    for _ in range(10):
        await guard.event("app_command_completion", interaction, SimpleNamespace(qualified_name="ban"))
        await guard.audit(guard.guild.me, Action.ban)
    assert "10 members banned" in guard.alerts.messages[0].embed.description
    assert guard.moderator not in guard.alex.roles


async def test_owner_is_only_reported(guard):
    await guard.delete(guard.owner)
    assert "change your password" in (await guard.last())["problem"]
    assert guard.owner.timed_out is None and guard.owner.private


async def test_only_an_alert(guard):
    await guard.set(staff_action="alert", tell_owner=False)
    await guard.delete(guard.alex)
    assert guard.moderator in guard.alex.roles and guard.alerts.messages[0].buttons == []
    assert not guard.owner.private


async def test_bots_lose_the_permissions_of_their_own_role(guard):
    own = guard.role("Nuker", 10, STAFF | 1024)
    own.managed = True
    bot = Member(guard.guild, "Nuker", [own], bot=True)
    own.tags = SimpleNamespace(bot_id=bot.id, is_bot_managed=lambda: True)
    await guard.delete(bot)
    assert own.permissions.value == 1024 and bot.timed_out is None and own in bot.roles
    own.error = fakes.forbidden()
    assert "permissions back" in await guard.press(guard.sam)
    own.error = None
    assert "Released" in await guard.press(guard.sam)
    assert own.permissions.value == STAFF | 1024


async def test_roles_above_the_bot_are_named(guard):
    high = guard.role("Boss", 60, 8)
    boss = Member(guard.guild, "Bo", [high, guard.moderator])
    await guard.delete(boss)
    incident = await guard.last()
    assert boss.roles == [guard.guild.default_role, high] and "@Boss" in incident["problem"]
    assert incident["saved"] == {"roles": [str(guard.moderator.id)]}
    assert "1 account with staff" in " ".join(await guard.service.problems())


async def test_roles_come_back_later_when_something_is_in_the_way(guard):
    await guard.delete(guard.alex)
    guard.guild.members.remove(guard.alex)
    assert "not on the server" in await guard.press(guard.sam)
    guard.guild.members.append(guard.alex)
    guard.guild.roles.remove(guard.moderator)
    assert "no longer exists" in await guard.press(guard.sam)


async def test_deleted_alert_channel_still_reaches_the_owner(guard):
    guard.guild.channels.remove(guard.alerts)
    await guard.delete(guard.alex)
    assert guard.owner.private and guard.moderator not in guard.alex.roles


async def test_survives_a_restart(guard):
    await guard.delete(guard.alex)
    await guard.service.trust(guard.robin.id, True)
    await guard.delete(guard.alex, 2)       # An update is waiting, and must not hold up the restart.
    guard.service.settle = 60
    assert await guard.doppler.registry.reload("serverguard")
    assert guard.service.trusted == {guard.robin.id}
    assert "Released" in await guard.press(guard.sam)
    assert guard.moderator in guard.alex.roles


# -------------------------------------------------------------- commands and page


async def test_commands(guard):
    assert "Timeout Members" in await guard.command("status", guard.robin)
    status = await guard.command("status", guard.sam)
    assert "timed out for 7 days" in status and "4 channels deleted" in status and "no warning" in status
    await guard.write(guard.robin, guard.trap)
    assert "Released robin" in await guard.command("release", guard.sam, account=guard.robin)
    assert "Nothing is in force" in await guard.command("release", guard.sam, account=guard.robin)
    # Released accounts can be caught again.
    await guard.write(guard.robin, guard.trap)
    assert guard.robin.timed_out


async def test_timeouts_that_ran_out_cannot_be_released(guard, monkeypatch):
    await guard.write(guard.robin, guard.trap)
    now = time.time()
    monkeypatch.setattr("time.time", lambda: now + 8 * 86400)
    _, page = await guard.call("GET", "/incidents")
    assert page["incidents"][0]["state"] == "over" and not page["incidents"][0]["can_release"]
    assert "any more" in await guard.press(guard.sam)


async def test_page(guard):
    await guard.write(guard.robin, guard.trap, "<b>scam</b>")
    await guard.delete(guard.alex)
    status, overview = await guard.call("GET", "/overview")
    assert status == 200 and overview["totals"] == {"trap": 1, "staff": 1, "held": 2}
    assert overview["trap"]["posted"] is False
    _, page = await guard.call("GET", "/incidents?kind=staff")
    (entry,) = page["incidents"]
    assert entry["user_id"] == str(guard.alex.id) and entry["state"] == "pause" and entry["can_release"]
    assert (await guard.call("GET", f"/incidents?before={entry['id']}"))[1]["incidents"][0]["text"] == "<b>scam</b>"
    status, done = await guard.call("POST", "/incidents/release", {"id": str(entry["id"])})
    assert status == 200 and done == {"name": "alex", "notes": []}
    assert (await guard.last())["released_by"] == "Dashboard"
    for body in ({}, {"id": 1}, {"id": "x"}, {"id": True}, []):
        assert (await guard.call("POST", "/incidents/release", body))[0] == 400
    assert (await guard.call("POST", "/incidents/release", {"id": "99"}))[0] == 404
    assert (await guard.call("GET", "/incidents?kind=x"))[0] == 400
    assert (await guard.call("GET", "/incidents?before=-1"))[0] == 400


async def test_accounts(guard):
    _, listed = await guard.call("GET", "/accounts")
    names = [entry["name"] for entry in listed["accounts"]]
    assert names == ["Olive", "Alex", "Sam"] and listed["accounts"][1]["powers"][0] == "Manage Channels"
    status, listed = await guard.call("POST", "/accounts/trust", {"id": str(guard.sam.id), "trusted": True})
    assert status == 200 and listed["accounts"][2]["trusted"]
    guard.guild.members.remove(guard.sam)
    _, listed = await guard.call("GET", "/accounts")
    assert listed["accounts"][-1] | {"id": 0} == listed["accounts"][-1] | {"id": 0, "here": False, "trusted": True}
    await guard.call("POST", "/accounts/trust", {"id": str(guard.sam.id), "trusted": False})
    assert guard.service.trusted == set()
    assert (await guard.call("POST", "/accounts/trust", {"id": "123", "trusted": True}))[0] == 404
    assert (await guard.call("POST", "/accounts/trust", {"id": "123", "trusted": 1}))[0] == 400


async def test_saving_a_trap_channel_moves_the_warning(guard):
    status, _ = await guard.call("POST", "/notice", {})
    assert status == 200 and await guard.service.notice_posted() and len(guard.trap.messages) == 1
    await guard.call("POST", "/notice", {})
    assert len(guard.trap.messages) == 1
    status, saved = await guard.call("PUT", "/settings", {"values": {"trap_channel_id": str(guard.memes.id)}})
    assert status == 200 and saved["problem"] == "" and not guard.trap.messages and len(guard.memes.messages) == 1
    _, saved = await guard.call("PUT", "/settings", {"values": {"trap_channel_id": str(guard.alerts.id)}})
    assert "must not be the same" in saved["problem"] and not guard.memes.messages
    await guard.call("PUT", "/settings", {"values": {"trap_channel_id": str(guard.general.id)}})
    await guard.call("PUT", "/settings", {"values": {"trap_channel_id": "0"}})
    assert not guard.general.messages
    assert (await guard.call("PUT", "/settings", {"values": {"trap_days": 28}}))[0] == 400
    assert (await guard.call("PUT", "/settings", {"values": []}))[0] == 400


async def test_offline_and_untrusted(guard, doppler):
    guard.bot.online.clear()
    assert (await guard.call("GET", "/overview"))[1]["connected"] is False
    assert (await guard.call("GET", "/accounts"))[1]["connected"] is False
    assert (await guard.call("POST", "/notice", {}))[0] == 503
    await guard.write(guard.robin, guard.trap)
    assert guard.robin.timed_out is None
    guard.bot.online.set()
    doppler.set_trusted(False)
    assert await doppler.registry.reload("serverguard")
    assert endpoints.declared() == []
    await guard.write(guard.robin, guard.trap)
    assert guard.robin.timed_out


async def test_old_entries_go_but_never_what_is_owed(guard):
    await guard.delete(guard.alex)
    await guard.write(guard.robin, guard.trap)
    for _ in range(505):
        await guard.store.add("trap", 1, "x", False, {})
    assert (await guard.store.totals())["trap"] == 500
    assert [entry["measure"] for entry in await guard.store.of(guard.alex.id)] == ["pause"]


async def test_broken_settings_are_repaired(guard):
    await guard.set(trap_days=9999, trap_action="explode", window_minutes=-5, trusted="{broken")
    config = await guard.service.config()
    assert (config["trap_days"], config["trap_action"], config["window_minutes"]) == (27, "timeout", 1)
    assert await guard.doppler.registry.reload("serverguard") and guard.service.trusted == set()


# --------------------------------------------------- Discord's own audit log entries


async def test_reads_real_audit_log_entries(doppler, monkeypatch):
    """Through discord.py's own parser, because what an entry holds depends on it."""
    server = real.Harness(doppler, monkeypatch)
    doppler.install(ROOT / "serverguard")
    assert await doppler.registry.load("serverguard"), doppler.registry.errors
    service = doppler.registry.loaded["serverguard"].instance.service
    seen = []

    async def acted(*arguments):
        seen.append(arguments)

    service.acted = acted
    old = [{"key": "name", "old_value": "general"}]
    new = [{"key": "name", "new_value": "raid"}]
    for action, changes, options in (
        (Action.channel_delete, old, None), (Action.role_delete, old, None), (Action.ban, [], None),
        (Action.webhook_create, new, None), (Action.channel_create, new, None), (Action.kick, [], None),
        (Action.member_prune, [], {"delete_member_days": "7", "members_removed": "12"}),
        (Action.channel_update, [], None),
    ):
        data = {"options": options} if options else {}
        server.receive("guild_audit_log_entry_create", id="1", user_id=str(real.OLLI), target_id=str(real.HELPER),
                       action_type=action.value, changes=changes, **data)
    for _ in range(20):
        await asyncio.sleep(0)
    assert seen == [
        (real.OLLI, "channels_deleted", "#general", 1), (real.OLLI, "roles_deleted", "@general", 1),
        (real.OLLI, "bans", "helper", 1), (real.OLLI, "webhooks_created", "raid", 1),
        (real.OLLI, "channels_created", "#raid", 1), (real.OLLI, "kicks", "helper", 1),
        (real.OLLI, "kicks", "pruned inactive members", 12),
    ]
    assert json.dumps(seen)
