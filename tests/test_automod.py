"""The filters of the Moderation plugin, whose ID is still automod. The rest is in test_moderation.py."""

import asyncio
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

INVITE = "https://discord.gg/"


class Channel(fakes.TextChannel):
    """A channel that also deletes messages and accepts notices that delete themselves."""

    category_id = None

    def __init__(self, guild, name):
        super().__init__(guild, name)
        self.notices = []
        self.bulk = []

    async def send(self, content=None, *, delete_after=None, **options):
        message = await super().send(content, **options)
        if delete_after:
            self.messages.remove(message)
            self.notices.append(message)
        return message

    async def delete_messages(self, messages, *, reason):
        await asyncio.sleep(0)
        if "manage_messages" in self.denied.get(self.guild.me.id, ()):
            raise fakes.forbidden()
        self.bulk.append(len(messages))
        for message in messages:
            if message in self.messages:
                self.messages.remove(message)


class Member(fakes.Member):
    """A member that can be muted and written to, and tells the plugin about it as Discord does."""

    timed_out = None
    timed_out_until = None
    timeout_error = None
    dm_error = None
    global_name = None
    display_avatar = None

    def __init__(self, guild, name, **options):
        super().__init__(guild, name, **options)
        self.name = name.lower()
        self.private = []

    @staticmethod
    def _now():
        return datetime.fromtimestamp(time.time(), UTC)  # Tests move this clock.

    def is_timed_out(self):
        return self.timed_out_until is not None and self.timed_out_until > self._now()

    async def timeout(self, until, *, reason):
        await asyncio.sleep(0)
        if self.timeout_error:
            raise self.timeout_error
        before = SimpleNamespace(timed_out_until=self.timed_out_until)
        self.timed_out = until and (until, reason)
        self.timed_out_until = until and self._now() + until
        for listener in self.guild.bot.extra_events.get("on_member_update", []):
            self.guild.tasks.append(asyncio.create_task(listener(before, self)))

    async def send(self, content, *, allowed_mentions):
        if self.dm_error:
            raise self.dm_error
        assert allowed_mentions.to_dict() == {"parse": []}
        self.private.append(content)


class Posted:
    """A message as the gateway delivers it."""

    webhook_id = None
    poll = None
    edited_at = None
    type = discord.MessageType.default

    def __init__(self, author, channel, content, seconds=0, files=(), forwarded=(), mentions=(), roles=()):
        self.id = fakes.next_id()
        self.author, self.channel, self.guild, self.content = author, channel, author.guild, content
        self.created_at = discord.utils.utcnow() + timedelta(seconds=seconds)
        self.attachments = [SimpleNamespace(filename=name, size=5) for name in files]
        self.message_snapshots = [SimpleNamespace(content=text) for text in forwarded]
        self.raw_mentions, self.raw_role_mentions = list(mentions), list(roles)
        channel.messages.append(self)

    async def delete(self):
        await asyncio.sleep(0)
        if "manage_messages" in self.channel.denied.get(self.guild.me.id, ()):
            raise fakes.forbidden()
        if self not in self.channel.messages:
            raise fakes.not_found()
        self.channel.messages.remove(self)

    @property
    def gone(self):
        return self not in self.channel.messages


class Harness:
    """Drives AutoMod through the events, settings and commands people use."""

    def __init__(self, doppler):
        self.doppler, self.bot, self.guild, self.registry = doppler, doppler.bot, doppler.guild, doppler.registry
        self.general, self.other, self.logs = (Channel(self.guild, name) for name in ("general", "other", "logs"))
        self.logs.deny(self.guild.everyone, "view_channel")
        self.guild.channels = [self.general, self.other, self.logs]
        self.guild.text_channels = list(self.guild.channels)
        self.guild.vanity_url_code = None
        self.guild.name = "Test"
        self.guild.tasks = []
        self.guild.me.roles = [self.guild.role("Doppler", position=50)]
        self.guild.me.guild_permissions = discord.Permissions(
            moderate_members=True, kick_members=True, ban_members=True
        )
        self.robin = Member(self.guild, "Robin")
        self.admin = Member(self.guild, "Sam", manage_guild=True)
        self.guild.members = [self.robin, self.admin]
        self.invites = {"ours": self.guild.id, "theirs": 5}
        self.lookups = []
        self.bot.fetch_invite = self.fetch_invite

    plugin = property(lambda self: self.registry.loaded["automod"].instance)
    checker = property(lambda self: self.plugin.checker)
    store = property(lambda self: self.plugin.moderation.store)

    async def fetch_invite(self, code, *, with_counts):
        self.lookups.append(code)
        await asyncio.sleep(0)
        found = self.invites.get(code)
        if isinstance(found, Exception):
            raise found
        if found is None:
            raise fakes.not_found()
        return SimpleNamespace(guild=SimpleNamespace(id=found))

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events.get(f"on_{name}", []):
            await listener(*arguments)

    async def post(self, content="Hello", author=None, channel=None, **options):
        message = Posted(author or self.robin, channel or self.general, content, **options)
        await self.event("message", message)
        return message

    async def edit(self, message, content, ago=0):
        message.content = content
        message.edited_at = discord.utils.utcnow() - timedelta(seconds=ago)
        await self.event("raw_message_edit", SimpleNamespace(message=message))

    def reports(self):
        """The log entries, as (title, text of the message, fields)."""
        return [
            (message.embed.title, message.embed.description, {item.name: item.value for item in message.embed.fields})
            for message in self.logs.messages
        ]

    async def command(self, name, user=None, **arguments):
        cog = self.bot.get_cog("Hira Moderation commands")
        command = {command.qualified_name: command for command in cog.walk_app_commands()}[f"automod {name}"]
        interaction = fakes.Interaction(user or self.admin, self.general)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


@pytest.fixture
async def automod(doppler):
    harness = Harness(doppler)
    doppler.install(ROOT / "automod")
    assert await doppler.registry.load("automod"), doppler.registry.errors
    await harness.set(log_channel_id=harness.logs.id, banned_words="badword\nspam*, *hack*\nvery rude, c++")
    return harness


async def test_reloading_leaves_nothing_behind(automod):
    for trusted in (False, True):
        automod.doppler.set_trusted(trusted)
        assert await automod.registry.reload("automod")
        assert len(automod.bot.tree.get_commands()) == 13
        assert (await automod.post("badword")).gone
        assert len(automod.logs.messages) == 1
        automod.logs.messages.clear()
    await automod.registry.unload("automod")
    assert automod.bot.tree.get_commands() == [] and not any(automod.bot.extra_events.values())


@pytest.mark.parametrize("text", [
    "a BadWord!", "ｂａｄｗｏｒｄ", "bad\u200bword", "**bad**word", "_badword_", "||bad||word", "spammer",
    "I got hacked", "very\n  rude", "I use C++ daily",
])
async def test_banned_words(automod, text):
    assert (await automod.post(text)).gone
    assert automod.reports()[0][0] == "🛡️ Banned words"


@pytest.mark.parametrize("text", ["badwords", "notspam", "very kind, not rude", "c", "", "*", "snake_case", "🛡️"])
async def test_harmless_text_stays(automod, text):
    assert not (await automod.post(text)).gone
    assert automod.logs.messages == []


async def test_unusable_entries_match_nothing_and_are_reported(automod):
    await automod.set(banned_words=f"*, **,,\n{'x' * 101}\n(a+)+$")
    assert not (await automod.post("anything")).gone
    assert (await automod.post("so (a+)+$")).gone
    status = await automod.command("status")
    assert "**Banned words:** 1" in status and "3 entries" in status


async def test_words_in_forwards_and_polls(automod):
    assert (await automod.post("", forwarded=["a badword"])).gone
    message = Posted(automod.robin, automod.general, "")
    message.poll = discord.Poll("Nice?", timedelta(hours=1))
    message.poll.add_answer(text="badword")
    await automod.event("message", message)
    assert message.gone


@pytest.mark.parametrize("text, removed", [
    (INVITE + "theirs", True), ("DISCORD.GG/theirs", True), ("[hi](https://discord.com/invite/theirs)", True),
    ("discordapp.com/invite/theirs?event=1", True), ("discord.gg/invite/theirs", True), (INVITE + "expired", True),
    (INVITE + "ours", False), (INVITE + "ours " + INVITE + "theirs", True), (INVITE + "friends", False),
    (INVITE + "Hira", False), ("https://discord.com/channels/1/2", False), ("notdiscord.gg/theirs", False),
])
async def test_invites(automod, text, removed):
    automod.guild.vanity_url_code = "hira"
    await automod.set(allowed_invites=f"{INVITE}friends\nother")
    assert (await automod.post(text)).gone is removed


async def test_invite_lookups_are_remembered_and_limited(automod):
    await automod.post(INVITE + "ours")
    await automod.post(INVITE + "ours", channel=automod.other)
    assert automod.lookups == ["ours"]
    automod.invites.update({f"own{number}": automod.guild.id for number in range(9)})
    assert (await automod.post(" ".join(f"{INVITE}own{number}" for number in range(9)))).gone
    assert len(automod.lookups) == 6


async def test_an_invite_that_cannot_be_looked_up_is_tried_again(automod):
    automod.invites["ours"] = fakes.http_error(discord.HTTPException, 500)
    assert (await automod.post(INVITE + "ours")).gone
    automod.invites["ours"] = automod.guild.id
    assert not (await automod.post(INVITE + "ours")).gone


async def test_invites_can_be_allowed(automod):
    await automod.set(block_invites=False)
    assert not (await automod.post(INVITE + "theirs")).gone


async def test_spam_across_channels(automod):
    await automod.set(spam_messages=4)
    messages = [
        await automod.post(f"message {number}", channel=[automod.general, automod.other][number % 2])
        for number in range(3)
    ]
    assert not any(message.gone for message in messages)
    messages += [await automod.post(f"message {number}") for number in range(3, 8)]
    assert all(message.gone for message in messages)
    # One burst is one violation, one notice and one report.
    assert len(automod.reports()) == len(automod.general.notices) == 1
    assert "4 messages within 5 seconds" in automod.reports()[0][2]["Why"]
    assert "Deleted 4 messages" in automod.reports()[0][2]["Result"]
    assert automod.robin.timed_out is None


async def test_slow_conversation_and_old_messages_after_a_reconnect(automod):
    for number in range(30):
        assert not (await automod.post(f"message {number}", seconds=number * 2 - 60)).gone


async def test_members_are_counted_separately(automod):
    kim = Member(automod.guild, "Kim")
    automod.guild.members.append(kim)
    for number in range(10):
        assert not (await automod.post(f"{number}", author=[automod.robin, kim][number % 2])).gone


async def test_repeated_text_and_files(automod):
    messages = [await automod.post("Free  NITRO", seconds=-20 + number * 6) for number in range(4)]
    assert all(message.gone for message in messages)
    assert automod.reports()[0][0] == "🛡️ Repeated messages"
    kim = Member(automod.guild, "Kim")
    automod.guild.members.append(kim)
    pictures = [await automod.post("", author=kim, files=["a.png"], seconds=-20 + n * 6) for n in range(4)]
    assert all(message.gone for message in pictures)
    alex = Member(automod.guild, "Alex")
    automod.guild.members.append(alex)
    # Stickers and the like carry nothing to compare.
    assert not any([(await automod.post("", author=alex, seconds=-20 + n * 6)).gone for n in range(4)])


async def test_mentions(automod):
    await automod.set(mention_limit=3)
    assert not (await automod.post("hi", mentions=[1, 1, 2], roles=[3])).gone
    assert (await automod.post("hi", mentions=[1, 2], roles=[3, 4])).gone


async def test_limits_can_be_turned_off(automod):
    await automod.set(spam_messages=0, repeat_limit=0, mention_limit=0)
    for _ in range(20):
        assert not (await automod.post("hi", mentions=range(60))).gone
    assert (await automod.command("status")).count("off") == 9


async def test_values_out_of_range(automod):
    await automod.set(spam_messages=1, spam_seconds=-5, repeat_limit=1, timeout_minutes=10**9, timeout_after=1)
    assert not (await automod.post("one")).gone
    assert (await automod.post("badword")).gone
    assert automod.robin.timed_out[0] == timedelta(days=28, seconds=-60)


async def test_edits(automod):
    message = await automod.post("fine")
    await automod.edit(message, "badword", ago=3600)  # Pinned, or a preview loaded, long after the edit.
    assert not message.gone
    await automod.edit(message, "badword")
    assert message.gone
    await automod.edit(message, "badword")
    assert len(automod.logs.messages) == 1

    preview = Posted(automod.robin, automod.general, "badword")
    await automod.event("raw_message_edit", SimpleNamespace(message=preview))
    assert not preview.gone
    # Editing is not sending.
    other = await automod.post("hello")
    for number in range(20):
        await automod.edit(other, f"hello {number}")
    assert not other.gone


async def test_who_and_what_is_not_checked(automod):
    role = automod.guild.role("Trusted")
    await automod.set(exempt_role_id=role.id)
    moderator = Member(automod.guild, "Mo")
    moderator.guild_permissions = discord.Permissions(manage_messages=True)
    helper = Member(automod.guild, "Bot")
    helper.bot = True
    trusted = Member(automod.guild, "Tru", roles=[role])
    for member in (moderator, helper, trusted):
        automod.guild.members.append(member)
        assert not (await automod.post("badword", author=member)).gone
    # Manage Server alone is no exception.
    assert (await automod.post("badword", author=automod.admin)).gone
    for change in ({"webhook_id": 5}, {"type": discord.MessageType.pins_add}, {"guild": None}):
        message = Posted(automod.robin, automod.general, "badword")
        vars(message).update(change)
        await automod.event("message", message)
        assert not message.gone


async def test_a_member_who_left_is_still_checked(automod):
    automod.guild.members.remove(automod.robin)
    await automod.set(timeout_after=1)
    user = SimpleNamespace(id=automod.robin.id, bot=False, guild=automod.guild, mention="<@1>", name="robin")
    assert (await automod.post("badword", author=user)).gone


async def test_ignored_channels(automod):
    assert "ignore" in await automod.command("ignore", channel=automod.other)
    assert not (await automod.post("badword", channel=automod.other)).gone
    # A real thread refuses to name its category while its channel is unknown.
    thread = fakes.Thread(automod.other, "Thread", discord.ChannelType.public_thread, True)
    thread.parent, thread.denied = None, {}
    await automod.set(notify=False)
    for thread.parent_id, gone in ((automod.other.id, False), (5, True)):
        assert (await automod.post("badword", channel=thread)).gone is gone
    assert automod.other.mention in await automod.command("status")
    assert await automod.registry.reload("automod")
    assert not (await automod.post("badword", channel=automod.other)).gone
    assert "check" in await automod.command("ignore", channel=automod.other, ignored=False)
    assert (await automod.post("badword", channel=automod.other)).gone


async def test_ignored_category(automod):
    category = automod.guild.channel("Category")
    await automod.command("ignore", channel=category)
    automod.general.category_id = category.id
    assert not (await automod.post("badword")).gone
    assert "still ignored" in await automod.command("ignore", channel=automod.general, ignored=False)


async def test_ignoring_at_the_same_time_and_cleaning_up(automod):
    await automod.set(ignored_channels="not json")
    assert (await automod.post("badword")).gone
    await automod.set(ignored_channels="[5]")
    await asyncio.gather(*(automod.command("ignore", channel=c) for c in (automod.general, automod.other)))
    saved = json.loads(await automod.plugin.settings.get("ignored_channels"))
    assert saved == sorted([automod.general.id, automod.other.id])


async def test_timeout_after_repeated_violations(automod):
    for _ in range(2):
        await automod.post("badword")
    assert automod.robin.timed_out is None
    await automod.post(INVITE + "theirs")
    assert automod.robin.timed_out == (timedelta(minutes=10), "Automatic: 3 warnings within 1 hour")
    assert "Muted until" in automod.reports()[-1][2]["Result"]
    # A running timeout is not replaced.
    for number in range(3):
        await automod.post(f"badword {number}")
    assert "Muted" not in automod.reports()[-1][2]["Result"]


async def test_simultaneous_violations_cause_one_timeout(automod):
    await automod.set(timeout_after=2)
    await asyncio.gather(*(automod.post(f"badword {number}") for number in range(3)))
    assert automod.robin.timed_out
    assert [("Muted" in fields.get("Result", "")) for _, _, fields in automod.reports()].count(True) == 1


async def test_old_violations_do_not_count(automod, monkeypatch):
    await automod.post("badword")
    await automod.post("badword")
    now = time.time()
    monkeypatch.setattr("time.time", lambda: now + 3700)
    await automod.post("badword")
    assert automod.robin.timed_out is None


async def test_missing_permissions(automod, caplog):
    await automod.set(timeout_after=1)
    automod.general.deny(automod.guild.me, "manage_messages")
    automod.guild.me.guild_permissions = discord.Permissions.none()
    for _ in range(2):
        assert not (await automod.post("badword")).gone
    result = automod.reports()[0][2]["Result"]
    assert "Manage Messages" in result and "Timeout Members" in result
    assert automod.general.notices == []  # It would claim that the message is gone.
    assert sum("Manage Messages" in record.message for record in caplog.records) == 1
    status = await automod.command("status")
    assert "cannot delete messages in #general." in status and "Timeout Members" in status


async def test_notice_does_not_repeat_the_word_or_flood(automod):
    for number in range(2):
        await automod.post(f"badword {number}")
    (notice,) = automod.general.notices
    assert "badword" not in notice.content and automod.robin.mention in notice.content
    assert notice.allowed_mentions.everyone is False and notice.allowed_mentions.users == [automod.robin]
    await automod.set(notify=False)
    await automod.post("badword", author=automod.admin)
    assert len(automod.general.notices) == 1


async def test_report_cannot_be_abused(automod):
    await automod.post("``` @everyone badword " + "x" * 3000)
    (_, text, fields) = automod.reports()[0]
    assert text.count("```") == 2 and len(text) < 1100
    assert automod.logs.messages[0].allowed_mentions.everyone is False
    assert str(automod.robin.id) in fields["Member"]


@pytest.mark.parametrize("problem", ["none", "deleted", "voice", "forbidden"])
async def test_works_without_a_log_channel(automod, problem):
    if problem == "forbidden":
        automod.logs.send_error = fakes.forbidden()
    else:
        automod.guild.channels.append(SimpleNamespace(id=7, mention="<#7>", name="voice"))
        await automod.set(log_channel_id={"none": 0, "deleted": 5, "voice": 7}[problem])
    assert (await automod.post("badword")).gone
    if problem in ("deleted", "voice"):
        assert "log channel no longer exists" in await automod.command("status")


async def test_status(automod):
    status = await automod.command("status")
    assert "**Banned words:** 5" in status and "⚠️" not in status
    assert "10 minutes after 3 warnings within 1 hour" in status
    automod.logs.denied.clear()
    await automod.set(exempt_role_id=automod.guild.id)
    status = await automod.command("status")
    assert "Everyone can see the log channel" in status and "nobody is checked" in status


async def test_test_command(automod):
    assert "Banned word" in await automod.command("test", text="a badword")
    assert "Invite link" in await automod.command("test", text=INVITE + "theirs")
    assert "No filter objects" in await automod.command("test", text="hello")
    assert automod.logs.messages == []


async def test_commands_need_manage_server(automod):
    for name, arguments in (("status", {}), ("test", {"text": "x"}), ("ignore", {"channel": automod.other})):
        assert "Manage Server" in await automod.command(name, user=automod.robin, **arguments)
    assert automod.bot.tree.get_command("automod").default_permissions.manage_guild
    automod.bot.online.clear()
    assert "still connecting" in await automod.command("status")


async def test_idle_members_are_forgotten(automod, monkeypatch):
    monkeypatch.setitem(vars(sys.modules["doppler_plugins.automod.checker"]), "MAX_MEMBERS", 2)
    for name in ("A", "B", "C"):
        member = Member(automod.guild, name)
        automod.guild.members.append(member)
        await automod.post("hi", author=member, seconds=-100)
    assert len(automod.checker._recent) == 1
