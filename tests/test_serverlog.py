"""Server Log, fed with Discord's own messages through discord.py's real parser.

Which change an audit log entry belongs to depends on how discord.py reads both, so no
fake objects stand in here. Only sending is replaced.
"""

import asyncio
import re
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

ADMIN, OLLI, SELF, HELPER = 11, 12, 13, 14
GUILD, MEMBER_ROLE, NEWS_ROLE = 1000, 1001, 1002
LOG, GENERAL, CATEGORY, TEMPORARY, LOUNGE = 2000, 2001, 2002, 2003, 2004
VIEW, SEND, EMBED = 1 << 10, 1 << 11, 1 << 14
AUDIT = 1 << 7
Action = discord.AuditLogAction


def user(user_id, name, **values):
    return {"id": str(user_id), "username": name, "discriminator": "0", "avatar": None, "global_name": None, **values}


USERS = {
    ADMIN: user(ADMIN, "sam"), OLLI: user(OLLI, "olli"), SELF: user(SELF, "doppler", bot=True),
    HELPER: user(HELPER, "helper", bot=True),
}


def member(user_id, roles=(), **values):
    return {
        "user": USERS.get(user_id) or user(user_id, f"user{user_id}"), "roles": [str(role) for role in roles],
        "joined_at": "2024-01-01T00:00:00+00:00", "nick": None, "flags": 0, "deaf": False, "mute": False, **values,
    }


def role(role_id, name, position=1, permissions=0, **values):
    return {
        "id": str(role_id), "name": name, "position": position, "permissions": str(permissions), "color": 0,
        "colors": {"primary_color": 0, "secondary_color": None, "tertiary_color": None}, "hoist": False,
        "managed": False, "mentionable": False, "flags": 0, **values,
    }


def channel(channel_id, name, kind=0, parent=None, overwrites=(), **values):
    return {
        "id": str(channel_id), "guild_id": str(GUILD), "name": name, "type": kind, "position": 0,
        "parent_id": parent and str(parent), "permission_overwrites": list(overwrites), "nsfw": False, **values,
    }


def overwrite(target, kind=0, allow=0, deny=0):
    return {"id": str(target), "type": kind, "allow": str(allow), "deny": str(deny)}


class Harness:
    def __init__(self, doppler, monkeypatch):
        self.doppler, self.bot, self.registry = doppler, doppler.bot, doppler.registry
        self.sent, self.attempts, self.error = [], 0, None
        self.state = state = self.bot._connection
        state._intents = discord.Intents.all()
        state.member_cache_flags = discord.MemberCacheFlags.all()
        self.bot.loop = asyncio.get_running_loop()
        state.user = SimpleNamespace(id=SELF)
        self.guild = self.bot.guild = discord.Guild(state=state, data={
            "id": str(GUILD), "name": "Test", "owner_id": str(ADMIN), "member_count": 4,
            "roles": [
                role(GUILD, "@everyone", 0, VIEW), role(MEMBER_ROLE, "Member", 1), role(NEWS_ROLE, "News", 2),
                role(1003, "Doppler", 5, VIEW | SEND | EMBED | AUDIT),
            ],
            "channels": [
                channel(LOG, "log", overwrites=[overwrite(GUILD, deny=VIEW), overwrite(1003, allow=VIEW)]),
                channel(GENERAL, "general", parent=CATEGORY), channel(CATEGORY, "Main", 4),
                channel(TEMPORARY, "Temporary", 4),
                channel(LOUNGE, "Lounge", 2, bitrate=64000, user_limit=0),
            ],
            "members": [member(ADMIN), member(OLLI, [MEMBER_ROLE]), member(SELF, [1003]), member(HELPER)],
        })
        state._guilds[GUILD] = self.guild

        async def send(target, *, embeds, allowed_mentions):
            await asyncio.sleep(0)
            self.attempts += 1
            if self.error:
                raise self.error
            assert allowed_mentions.to_dict() == {"parse": []}
            assert len(embeds) <= 10 and sum(map(len, embeds)) <= 6000
            assert all(len(embed.description) <= 4096 for embed in embeds)
            self.sent.append((target.id, embeds))

        monkeypatch.setattr(discord.TextChannel, "send", send)

    plugin = property(lambda self: self.registry.loaded["serverlog"].instance)
    service = property(lambda self: self.plugin.service)

    def hurry(self):
        self.service.trail.patience = 0.05
        self.service.gather = self.service.retry = 0.01

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    def receive(self, event, **data):
        """An event from Discord, as discord.py gets it."""
        getattr(self.state, f"parse_{event}")({"guild_id": str(GUILD), **data})

    def audit(self, action, target, by=ADMIN, reason=None, **changed):
        self.receive(
            "guild_audit_log_entry_create", id="1", user_id=str(by), target_id=str(target), reason=reason,
            action_type=action.value,
            changes=[{"key": key.replace("add_", "$add").replace("remove_", "$remove"), "new_value": value}
                     for key, value in changed.items()],
        )

    def move_roles(self, by=ADMIN, given=(), taken=(), target=OLLI, reason=None):
        changed = {}
        if given:
            changed["add_"] = [{"id": str(role_id), "name": "x"} for role_id in given]
        if taken:
            changed["remove_"] = [{"id": str(role_id), "name": "x"} for role_id in taken]
        self.audit(Action.member_role_update, target, by, reason, **changed)

    async def entries(self):
        """Every entry sent since the last call, once nothing is left to write or send."""
        for _ in range(5):
            await asyncio.sleep(0)
        async with asyncio.timeout(5):
            await self.service._idle.wait()
            while self.service._queue:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        embeds = [embed for _, batch in self.sent for embed in batch]
        self.sent.clear()
        return embeds

    async def entry(self):
        embeds = await self.entries()
        assert len(embeds) == 1, [embed.title for embed in embeds]
        return embeds[0].title, embeds[0].description

    async def command(self, name, user_id=ADMIN):
        cog = self.bot.get_cog("ServerLogCog")
        command = {command.name: command for command in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(self.guild.get_member(user_id), self.guild.get_channel(GENERAL))
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


@pytest.fixture
async def log(doppler, monkeypatch):
    harness = Harness(doppler, monkeypatch)
    doppler.install(ROOT / "serverlog")
    assert await doppler.registry.load("serverlog"), doppler.registry.errors
    harness.hurry()
    await harness.set(log_channel_id=LOG)
    return harness


async def test_reloading_leaves_nothing_behind(log):
    for _ in range(2):
        background = log.plugin._background
        assert await log.registry.reload("serverlog")
        assert background.done()
        assert [command.name for command in log.bot.tree.get_commands()] == ["serverlog"]
    await log.registry.unload("serverlog")
    assert log.bot.tree.get_commands() == [] and not any(log.bot.extra_events.values())


async def test_works_from_an_untrusted_source(log):
    log.doppler.set_trusted(False)
    assert await log.registry.reload("serverlog")
    log.hurry()
    log.receive("guild_member_add", **member(50))
    assert (await log.entry())[0] == "Member joined"


async def test_unloading_sends_what_was_noted(log):
    log.service.trail.patience = log.service.gather = 60
    log.receive("guild_member_remove", user=USERS[OLLI])
    await asyncio.sleep(0.01)
    async with asyncio.timeout(3):
        await log.registry.unload("serverlog")
    assert [embed.title for _, batch in log.sent for embed in batch] == ["Member left"]


async def test_unloading_does_not_wait_for_a_connection(log):
    log.bot.online.clear()
    assert await log.registry.reload("serverlog")
    async with asyncio.timeout(2):
        await log.registry.unload("serverlog")


async def test_joins(log):
    log.receive("guild_member_add", **member(50))
    title, text = await log.entry()
    assert title == "Member joined" and "<@50> (user50)" in text and "Account created" in text

    log.receive("guild_member_add", **member(51, user=user(51, "music", bot=True)))
    log.audit(Action.bot_add, 51)
    title, text = await log.entry()
    assert title == "Bot added" and "**By:** <@11> (sam)" in text


async def test_leaving_kicks_and_bans(log):
    log.receive("guild_member_remove", user=USERS[OLLI])
    title, text = await log.entry()
    assert title == "Member left" and f"<@&{MEMBER_ROLE}>" in text and "By:" not in text

    # The entry can come before the change or after it.
    log.receive("guild_member_add", **member(50))
    log.receive("guild_member_add", **member(51))
    await log.entries()
    log.audit(Action.kick, 50, reason="Spam")
    log.receive("guild_member_remove", user=user(50, "user50"))
    title, text = await log.entry()
    assert title == "Member kicked" and "<@11> (sam)" in text and "**Reason:** Spam" in text
    log.receive("guild_member_remove", user=user(51, "user51"))
    await asyncio.sleep(0.01)
    log.audit(Action.ban, 51)
    assert (await log.entry())[0] == "Member banned"


async def test_leaving_without_being_loaded(log):
    log.receive("guild_member_remove", user=user(99, "ghost"))
    title, text = await log.entry()
    assert title == "Member left" and "<@99> (ghost)" in text and "not loaded" in text


async def test_member_roles(log):
    log.receive("guild_member_update", **member(OLLI, [NEWS_ROLE]))
    # Somebody else's change to the same member must not be taken for this one.
    log.move_roles(by=HELPER, given=[1003])
    log.move_roles(given=[NEWS_ROLE], taken=[MEMBER_ROLE], reason="Asked")
    title, text = await log.entry()
    assert title == "Member roles changed"
    assert f"**Added:** <@&{NEWS_ROLE}>" in text and f"**Removed:** <@&{MEMBER_ROLE}>" in text
    assert "**By:** <@11> (sam)" in text and "**Reason:** Asked" in text


async def test_an_entry_is_used_once(log):
    log.move_roles(given=[NEWS_ROLE])
    for roles in ([MEMBER_ROLE, NEWS_ROLE], [MEMBER_ROLE], [MEMBER_ROLE, NEWS_ROLE]):
        log.receive("guild_member_update", **member(OLLI, roles))
        await asyncio.sleep(0.01)
    texts = [embed.description for embed in await log.entries()]
    assert len(texts) == 3 and sum("By:" in text for text in texts) == 1


async def test_names(log):
    log.receive("guild_member_update", **member(OLLI, [MEMBER_ROLE], nick="*Ol*"))
    log.audit(Action.member_update, OLLI, communication_disabled_until="2027-01-01T00:00:00+00:00")
    log.audit(Action.member_update, OLLI, by=OLLI, nick="*Ol*")
    title, text = await log.entry()
    assert title == "Nickname changed" and r"none → \*Ol\*" in text and "By:" not in text

    renamed = user(OLLI, "oliver", global_name="[x](https://evil.example)")
    log.receive("guild_member_update", **member(OLLI, [MEMBER_ROLE], nick="*Ol*", user=renamed))
    title, text = await log.entry()
    assert title == "Name changed" and "**Username:** olli → oliver" in text
    assert r"none → \[x](https://evil.example)" in text


async def test_other_member_updates_are_not_logged(log):
    log.receive("guild_member_update", **member(OLLI, [MEMBER_ROLE], avatar="abc"))
    assert await log.entries() == []


async def test_server_roles(log):
    log.receive("guild_role_create", role=role(1009, "New role"))
    log.audit(Action.role_create, 1009, name="New role")
    title, text = await log.entry()
    assert title == "Role created" and "@New role" in text and "<@11>" in text

    colours = {"primary_color": 0xFF0000, "secondary_color": 0x00FF00, "tertiary_color": None}
    log.receive("guild_role_update", role=role(
        1009, "Staff", 7, 1 << 1 | VIEW, color=0xFF0000, colors=colours, hoist=True, mentionable=True,
    ))
    log.audit(Action.role_update, 1009, permissions=str(1 << 1 | VIEW))
    title, text = await log.entry()
    assert title == "Role changed" and "**By:** <@11>" in text
    for line in ("New role → Staff", "none → #ff0000, #00ff00", "separately:** no → yes", "mention it:** no → yes",
                 "**Permissions added:** Kick Members, View Channel"):
        assert line in text

    log.receive("guild_role_update", role=role(
        1009, "Staff", 8, 1 << 1, color=0xFF0000, colors=colours, hoist=True, mentionable=True,
    ))
    assert "**Permissions removed:** View Channel" in (await log.entry())[1]

    log.receive("guild_role_delete", role_id="1009")
    log.audit(Action.role_delete, 1009)
    title, text = await log.entry()
    assert title == "Role deleted" and "@Staff" in text and "<@11>" in text


async def test_moving_a_role_or_channel_is_not_logged(log):
    log.receive("guild_role_update", role=role(MEMBER_ROLE, "Member", 9))
    log.receive("channel_update", **channel(LOG, "log", position=9, topic="", overwrites=[
        overwrite(1003, allow=VIEW), overwrite(GUILD, deny=VIEW),
    ]))
    assert await log.entries() == []


async def test_channels(log):
    log.receive("channel_create", **channel(2009, "plans", parent=CATEGORY))
    log.audit(Action.channel_create, 2009, name="plans")
    title, text = await log.entry()
    assert title == "Text channel created" and "#plans" in text and "**Category:** Main" in text and "<@11>" in text

    log.receive("channel_update", **channel(
        2009, "ideas", 5, topic="Share *them*", nsfw=True, rate_limit_per_user=10,
    ))
    log.audit(Action.channel_update, 2009, name="ideas")
    title, text = await log.entry()
    assert title == "Announcement channel changed" and "<@11>" in text
    for line in ("plans → ideas", "Text channel → Announcement channel", "Main → none", r"none → Share \*them\*",
                 "Age-restricted:** no → yes", "off → 10 seconds"):
        assert line in text

    log.receive("channel_update", **channel(LOUNGE, "Lounge", 2, bitrate=96000, user_limit=5))
    text = (await log.entry())[1]
    assert "64 kbps → 96 kbps" in text and "none → 5" in text

    log.receive("channel_delete", **channel(2009, "ideas", 5))
    log.audit(Action.channel_delete, 2009)
    title, text = await log.entry()
    assert title == "Announcement channel deleted" and "#ideas" in text and "<@11>" in text


async def test_channel_permissions(log):
    log.receive("channel_update", **channel(GENERAL, "general", parent=CATEGORY, overwrites=[
        overwrite(GUILD, deny=VIEW), overwrite(MEMBER_ROLE, allow=VIEW | SEND), overwrite(OLLI, 1, deny=SEND),
    ]))
    log.audit(Action.overwrite_create, GENERAL)
    title, text = await log.entry()
    assert title == "Text channel changed" and "**By:** <@11>" in text
    assert "@everyone: ❌ View Channel" in text and f"<@&{MEMBER_ROLE}>: ✅ View Channel, Send Messages" in text
    assert f"<@{OLLI}>: ❌ Send Messages" in text

    log.receive("channel_update", **channel(GENERAL, "general", parent=CATEGORY, overwrites=[
        overwrite(GUILD, deny=VIEW), overwrite(MEMBER_ROLE, allow=VIEW),
    ]))
    text = (await log.entry())[1]
    assert f"<@&{MEMBER_ROLE}>: ➖ Send Messages" in text and f"<@{OLLI}>: ➖ Send Messages" in text


async def test_deleting_a_role_does_not_log_every_channel(log):
    private = [overwrite(MEMBER_ROLE, allow=VIEW)]
    log.receive("channel_update", **channel(GENERAL, "general", parent=CATEGORY, overwrites=private))
    await log.entry()
    log.receive("guild_role_delete", role_id=str(MEMBER_ROLE))
    log.receive("channel_update", **channel(GENERAL, "general", parent=CATEGORY))
    assert (await log.entry())[0] == "Role deleted"


@pytest.mark.parametrize("category_first", [True, False])
async def test_a_category_change_is_logged_once(log, category_first):
    private = [overwrite(GUILD, deny=VIEW)]
    updates = [channel(CATEGORY, "Main", 4, overwrites=private),
               channel(GENERAL, "general", parent=CATEGORY, overwrites=private)]
    for update in updates if category_first else reversed(updates):
        log.receive("channel_update", **update)
    log.audit(Action.overwrite_create, CATEGORY)
    title, text = await log.entry()
    assert title == "Category changed" and "Main" in text


async def test_a_category_can_be_left_out(log):
    await log.set(ignored_category_id=TEMPORARY)
    log.receive("channel_create", **channel(2009, "Room", 2, TEMPORARY, bitrate=64000, user_limit=0))
    log.receive("channel_update", **channel(2009, "Room 2", 2, TEMPORARY, bitrate=64000, user_limit=0))
    log.receive("channel_delete", **channel(2009, "Room 2", 2, TEMPORARY))
    assert await log.entries() == []


async def test_changes_by_bots_can_be_left_out(log):
    await log.set(log_bot_changes=False)
    log.move_roles(by=HELPER, given=[NEWS_ROLE])
    log.receive("guild_member_update", **member(OLLI, [MEMBER_ROLE, NEWS_ROLE]))
    assert await log.entries() == []
    log.move_roles(taken=[NEWS_ROLE])
    log.receive("guild_member_update", **member(OLLI, [MEMBER_ROLE]))
    assert (await log.entry())[0] == "Member roles changed"


async def test_everything_can_be_turned_off(log):
    async def happen():
        log.receive("guild_member_add", **member(50))
        log.receive("guild_member_update", **member(50, [NEWS_ROLE], nick="x", user=user(50, "other")))
        log.receive("guild_member_remove", user=user(50, "other"))
        log.receive("guild_role_create", role=role(1009, "a"))
        log.receive("guild_role_update", role=role(1009, "b"))
        log.receive("guild_role_delete", role_id="1009")
        log.receive("channel_create", **channel(2009, "a"))
        log.receive("channel_update", **channel(2009, "b"))
        log.receive("channel_delete", **channel(2009, "b"))
        return await log.entries()

    assert len(await happen()) == 11
    await log.set(log_channel_id=0)
    assert await happen() == []
    options = ("log_joins", "log_leaves", "log_member_roles", "log_names", "log_roles", "log_channels")
    await log.set(log_channel_id=LOG, **dict.fromkeys(options, False))
    assert await happen() == []


async def test_a_rush_is_sent_in_few_messages(log):
    for number in range(100, 135):
        log.receive("guild_member_add", **member(number))
    await asyncio.sleep(0)
    assert len(await log.entries()) == 35
    assert log.attempts <= 5


async def test_long_entries_fit(log):
    for number in range(3):
        log.receive("channel_update", **channel(GENERAL, "general", parent=CATEGORY, overwrites=[
            overwrite(3000 + target, 1, deny=(1 << 40) - 1 if number % 2 == 0 else 0) for target in range(60)
        ]))
        await asyncio.sleep(0.01)
    texts = [embed.description for embed in await log.entries()]
    assert len(texts) == 3 and all(re.search(r"… and \d+ more$", text) for text in texts)


async def test_retries_when_discord_does_not_answer(log):
    log.error = fakes.http_error(discord.DiscordServerError, 503)
    log.receive("guild_member_add", **member(50))
    async with asyncio.timeout(5):
        while log.attempts < 2:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    assert "could not be reached" in await log.command("status")
    log.error = None
    assert (await log.entry())[0] == "Member joined"
    assert "⚠️" not in await log.command("status")


async def test_says_so_when_entries_had_to_be_dropped(log, monkeypatch):
    monkeypatch.setitem(type(log.service)._write.__globals__, "MAX_QUEUE", 3)
    log.error = OSError()
    for number in range(100, 105):
        log.receive("guild_member_add", **member(number))
    await fakes.settle(log.doppler.registry)
    log.error = None
    embeds = await log.entries()
    assert embeds[0].description.startswith("2 older entries") and len(embeds) == 4
    log.receive("guild_member_add", **member(105))
    assert (await log.entry())[0] == "Member joined"


async def test_refused_messages_are_not_repeated(log):
    log.error = fakes.forbidden()
    log.receive("guild_member_add", **member(50))
    assert await log.entries() == [] and log.attempts == 1
    assert "did not allow" in await log.command("status")


async def test_commands(log):
    assert "⚠️" not in await log.command("status")
    assert "Sent a test entry" in await log.command("test")
    assert (await log.entry())[0] == "Test entry"
    for name in ("status", "test"):
        assert "Manage Server" in await log.command(name, OLLI)
    log.error = fakes.http_error(discord.DiscordServerError, 500)
    assert "Try again" in await log.command("test")
    log.bot.online.clear()
    assert "still connecting" in await log.command("status")


@pytest.mark.parametrize("wrong, message", [
    (0, "Choose a log channel"), (5, "no longer exists"), (LOUNGE, "normal text channel"),
    (GENERAL, "Send Messages, Embed Links"),
])
async def test_problems_with_the_log_channel(log, wrong, message):
    log.receive("guild_role_update", role=role(1003, "Doppler", 5))
    await log.entries()
    await log.set(log_channel_id=wrong)
    status = await log.command("status")
    assert message in status and "View Audit Log" in status
    assert message in await log.command("test")
    assert log.sent == []


async def test_warns_about_a_public_log_channel(log):
    await log.set(log_channel_id=GENERAL)
    assert "Everyone can see" in await log.command("status")


def voice(user_id, channel_id, **values):
    return {
        "user_id": str(user_id), "channel_id": channel_id and str(channel_id), "session_id": "x", "deaf": False,
        "mute": False, "self_deaf": False, "self_mute": False, "self_video": False, "suppress": False, **values,
    }


async def test_voice_channels(log):
    log.receive("channel_create", **channel(2050, "Games", 2, TEMPORARY, bitrate=64000, user_limit=0))
    await log.entries()
    log.receive("voice_state_update", **voice(OLLI, LOUNGE))
    log.receive("voice_state_update", **voice(OLLI, None))
    assert await log.entries() == []  # Off until somebody turns it on.

    await log.set(log_voice=True, ignored_category_id=TEMPORARY)
    log.receive("voice_state_update", **voice(OLLI, LOUNGE))
    title, text = await log.entry()
    assert title == "Voice channel joined" and "<@12> (olli)" in text and "#Lounge" in text
    log.receive("voice_state_update", **voice(OLLI, LOUNGE, self_mute=True))
    assert await log.entries() == []
    log.receive("voice_state_update", **voice(OLLI, 2050))
    title, text = await log.entry()
    assert title == "Voice channel switched" and "#Lounge → #Games" in text
    log.receive("voice_state_update", **voice(OLLI, None))  # Left a channel in the category to leave out.
    assert await log.entries() == []
    log.receive("voice_state_update", **voice(OLLI, LOUNGE))
    assert (await log.entry())[0] == "Voice channel joined"
    log.receive("voice_state_update", **voice(OLLI, None))
    assert (await log.entry())[0] == "Voice channel left"
