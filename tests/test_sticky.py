"""Sticky Message: staying at the bottom, commands and the page's endpoints."""

import asyncio
import time
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

from dopplerbot.plugins import endpoints


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.guild.name, self.guild.member_count = "The {members} Tavern", 1284
        self.channel = self.add_channel("general")
        self.staff = fakes.Member(self.guild, "Alex", manage_guild=True)
        self.member = fakes.Member(self.guild, "Kim")

    plugin = property(lambda self: self.doppler.registry.loaded["sticky"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    cog = property(lambda self: self.bot.get_cog("StickyCog"))
    texts = property(lambda self: [message.content for message in self.channel.messages])

    def add_channel(self, name):
        """Discord often announces a message before it answers the request that sent it."""
        channel = self.guild.channel(name)
        send = channel.send

        async def announced(*args, **options):
            message = await send(*args, **options)
            if self.cog:
                await self.cog.on_message(message)
            return message

        channel.send = announced
        return channel

    async def load(self):
        assert await self.doppler.registry.load("sticky"), self.doppler.registry.errors
        service = self.service
        vars(__import__(type(service).__module__, fromlist=["x"]))["SETTLE"] = 0
        return self

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/sticky{path}", **options) as response:
            return response.status, await response.json()

    async def save(self, channel=None, new=False, **sticky):
        channel = channel or self.channel
        body = {"channel_id": str(channel.id), "sticky": {"text": "Read the rules"} | sticky, "new": new}
        status, answer = await self.call("POST", "/save", body)
        assert status == 200, answer
        return self.service.stickies[channel.id]

    async def say(self, text="Hi", author=None, channel=None, webhook_id=None):
        message = fakes.Message(channel or self.channel, text)
        message.author, message.webhook_id = author or self.member, webhook_id
        message.channel.messages.append(message)
        await self.cog.on_message(message)
        return message

    async def remove(self, *messages):
        for message in messages:
            self.channel.messages.remove(message)
        ids = {message.id for message in messages}
        if len(ids) == 1:
            await self.cog.on_raw_message_delete(SimpleNamespace(channel_id=self.channel.id, message_id=ids.pop()))
        else:
            await self.cog.on_raw_bulk_message_delete(SimpleNamespace(channel_id=self.channel.id, message_ids=ids))

    async def rest(self, sticky=None):
        """Let the time between two moves pass, and wait until nothing is left to do."""
        sticky = sticky or self.service.stickies[self.channel.id]
        sticky.posted_at = 0
        sticky.changed.set()
        async with asyncio.timeout(3):
            while sticky.task and not sticky.task.done() and not sticky.problem:  # noqa: ASYNC110
                await asyncio.sleep(0.001)

    async def command(self, name, user=None, channel=None, **arguments):
        interaction = fakes.Interaction(user or self.staff, channel or self.channel)
        command = {command.name: command for command in self.cog.walk_app_commands()}[name]
        try:
            await command.callback(self.cog, interaction, **arguments)
        except Exception as error:
            await self.cog.cog_app_command_error(interaction, error)
        return interaction

    async def write(self, title="", text="", **options):
        form = (await self.command("write", **options)).modal
        form.heading._value, form.text._value = title, text
        interaction = fakes.Interaction(self.staff, self.channel)
        try:
            await form.on_submit(interaction)
        except Exception as error:
            await form.on_error(interaction, error)
        return interaction.last


@pytest.fixture
async def sticky(doppler, http):
    doppler.install(ROOT / "sticky")
    return await Harness(doppler, http).load()


# --------------------------------------------------------------------- moving

async def test_stays_at_the_bottom(sticky):
    entry = await sticky.save()
    assert sticky.texts == ["Read the rules"]
    (message,) = sticky.channel.messages
    assert message.silent and not message.allowed_mentions.everyone and not message.allowed_mentions.roles
    for number in range(3):
        await sticky.say(str(number))
        await sticky.rest()
    assert sticky.texts == ["0", "1", "2", "Read the rules"]
    assert entry.below == set() and await sticky.store.leftovers() == []
    (row,) = await sticky.store.all()
    assert row["message_id"] == entry.message_id == sticky.channel.messages[-1].id


async def test_waits_between_moves(sticky):
    entry = await sticky.save(wait=60)
    for number in range(5):
        await sticky.say(str(number))
    await asyncio.sleep(0.05)
    assert sticky.texts[0] == "Read the rules" and len(sticky.texts) == 6
    assert 55 < entry.moment - time.time() <= 60
    await sticky.rest()
    assert sticky.texts == ["0", "1", "2", "3", "4", "Read the rules"]


async def test_number_of_messages(sticky):
    await sticky.save(after=3)
    first = await sticky.say("1")
    await sticky.say("2")
    await sticky.remove(first)   # What is gone does not count.
    await sticky.say("3")
    await sticky.rest()
    assert sticky.texts == ["Read the rules", "2", "3"]
    await sticky.say("4")
    await sticky.rest()
    assert sticky.texts == ["2", "3", "4", "Read the rules"]


async def test_who_counts(sticky):
    await sticky.save()
    other = fakes.Member(sticky.guild, "Other bot")
    other.bot = True
    await sticky.say("bot", other)
    await sticky.say("webhook", webhook_id=5)
    await sticky.rest()
    assert sticky.texts[0] == "Read the rules"
    await sticky.say("another plugin", sticky.guild.me)
    await sticky.rest()
    assert sticky.texts[-1] == "Read the rules"
    await sticky.save(bots=True)
    await sticky.say("bot", other)
    await sticky.rest()
    assert sticky.texts[-1] == "Read the rules"


async def test_messages_written_while_it_is_sent(sticky):
    entry = await sticky.save()
    send = sticky.channel.send

    async def slow(*args, **options):
        await sticky.say("before")
        message = await send(*args, **options)
        await sticky.say("after")
        return message

    sticky.channel.send = slow
    await sticky.say("first")
    entry.posted_at, before = 0, entry.message_id
    await sticky.service.move(entry)
    sticky.channel.send = send
    assert sticky.texts == ["first", "before", "Read the rules", "after"] and entry.message_id != before
    assert entry.below == {sticky.channel.messages[-1].id}
    await sticky.rest()
    assert sticky.texts == ["first", "before", "after", "Read the rules"]


async def test_comes_back_when_the_channel_is_cleared(sticky):
    await sticky.save(after=10)
    await sticky.say("1")
    await sticky.remove(*sticky.channel.messages)
    await sticky.rest()
    assert sticky.texts == ["Read the rules"]
    await sticky.remove(*sticky.channel.messages)
    await sticky.rest()
    assert sticky.texts == ["Read the rules"]


async def test_gives_up_for_a_while_when_something_keeps_deleting_it(sticky):
    entry = await sticky.save()
    for _ in range(3):
        assert not entry.problem
        await sticky.remove(*sticky.channel.messages)
        posted = time.time()
        entry.posted_at = 0
        entry.changed.set()
        async with asyncio.timeout(3):
            while not entry.message_id and not entry.problem:  # noqa: ASYNC110
                await asyncio.sleep(0.001)
        entry.posted_at = posted
    assert "again and again" in entry.problem and sticky.texts == []
    assert entry.moment - time.time() > 290
    assert (await sticky.store.all())[0]["problem"] == entry.problem
    await sticky.save(after=2)   # Saving tries again at once.
    assert sticky.texts == ["Read the rules"] and not entry.problem


async def test_failures_are_explained_and_retried(sticky):
    entry = await sticky.save()
    sticky.channel.send_error = fakes.forbidden()
    await sticky.say()
    await sticky.rest()
    assert "does not let" in entry.problem and sticky.texts == ["Read the rules", "Hi"]
    assert entry.moment - time.time() > 290
    _, overview = await sticky.call("GET", "/overview")
    assert overview["stickies"][0]["problem"] == entry.problem
    sticky.channel.send_error = None
    entry.retry_at, entry.problem = 0, ""
    await sticky.rest()
    assert sticky.texts == ["Hi", "Read the rules"]


async def test_old_copies_are_deleted_later_if_need_be(sticky):
    entry = await sticky.save()
    partial = sticky.channel.get_partial_message

    def stuck(message_id):
        async def delete():
            raise fakes.http_error(discord.HTTPException, 500)
        return SimpleNamespace(delete=delete)

    sticky.channel.get_partial_message = stuck
    await sticky.say()
    await sticky.rest()
    assert sticky.texts == ["Read the rules", "Hi", "Read the rules"] and not entry.problem
    sticky.channel.get_partial_message = partial
    await sticky.service.tidy()
    assert sticky.texts == ["Hi", "Read the rules"] and await sticky.store.leftovers() == []


async def test_a_database_error_leaves_no_copy_behind(sticky):
    entry = await sticky.save()
    posted = sticky.store.posted

    async def broken(*args):
        raise OSError("disk full")

    sticky.store.posted = broken
    await sticky.say()
    await sticky.rest()
    sticky.store.posted = posted
    assert sticky.texts == ["Read the rules", "Hi"] and "log" in entry.problem


async def test_channels_do_not_affect_each_other(sticky):
    other = sticky.add_channel("other")
    await sticky.save()
    second = await sticky.save(other, text="Other")
    await sticky.say(channel=sticky.add_channel("third"))
    await sticky.say()
    await asyncio.gather(sticky.rest(), sticky.rest(second))
    assert sticky.texts == ["Hi", "Read the rules"] and [m.content for m in other.messages] == ["Other"]


# ------------------------------------------------------------------ restarting

async def reload(sticky, between):
    assert await sticky.doppler.registry.unload("sticky")
    assert sticky.bot.tree.get_commands() == [] and endpoints.declared() == []
    between()
    await sticky.load()
    async with asyncio.timeout(3):
        while sticky.service._look.is_set():  # noqa: ASYNC110
            await asyncio.sleep(0.001)
    await fakes.settle(sticky.doppler.registry, 20)


@pytest.mark.parametrize("history", [True, False])
async def test_restart(sticky, history):
    await sticky.save()
    mine = sticky.channel.messages[-1].id
    sticky.channel.last_message_id = mine
    if not history:
        sticky.channel.deny(sticky.guild.me, "read_message_history")
    await reload(sticky, lambda: None)
    assert sticky.service.stickies[sticky.channel.id].message_id == mine   # Nothing happened, so it stays.

    def write():
        sticky.channel.messages.append(fakes.Message(sticky.channel, "while away"))
        sticky.channel.last_message_id = sticky.channel.messages[-1].id

    await reload(sticky, write)
    await sticky.rest()
    assert sticky.texts == ["while away", "Read the rules"]


async def test_deleted_while_away(sticky):
    await sticky.save()
    await reload(sticky, sticky.channel.messages.clear)
    await sticky.rest()
    assert sticky.texts == ["Read the rules"]


async def test_reconnecting_looks_again(sticky):
    await sticky.save()
    sticky.channel.messages.append(fakes.Message(sticky.channel, "missed"))
    await sticky.cog.on_ready()
    await fakes.settle(sticky.doppler.registry, 20)
    await sticky.rest()
    assert sticky.texts == ["missed", "Read the rules"]


async def test_untrusted_source(doppler, http):
    doppler.install(ROOT / "sticky")
    doppler.set_trusted(False)
    sticky = await Harness(doppler, http).load()
    assert endpoints.declared() == []
    assert "stays at the bottom" in await sticky.write(text="Hello")
    assert sticky.texts == ["Hello"]


async def test_newer_database_is_left_alone(sticky):
    await sticky.plugin.ctx.db.execute("PRAGMA user_version = 99")
    await sticky.doppler.registry.unload("sticky")
    assert not await sticky.doppler.registry.load("sticky")
    assert endpoints.declared() == [] and sticky.bot.tree.get_commands() == []


# ------------------------------------------------------------------ endpoints

async def test_editing(sticky):
    await sticky.save()
    key = {"channel_id": str(sticky.channel.id)}
    first = sticky.channel.messages[0]
    await sticky.save(wait=30)   # Nothing that members see, so it stays where it is.
    assert sticky.channel.messages == [first]
    await sticky.save(style="card", title="Rules of {server}", text="{members} {nope}", colour="#00FF00",
                      image="https://example.com/a.png")
    (message,) = sticky.channel.messages
    assert message.content is None and message.embed.title == "Rules of The {members} Tavern"
    assert message.embed.description == "1,284 {nope}" and message.embed.colour.value == 0x00FF00

    assert (await sticky.call("POST", "/save", {**key, "sticky": {"text": "x"}, "new": True}))[0] == 409
    assert (await sticky.call("POST", "/turn", {**key, "enabled": False}))[1]["problem"] is None
    await sticky.say()
    await sticky.rest()
    assert sticky.texts == ["Hi"]
    await sticky.save(text="Changed while off")
    assert sticky.texts == ["Hi"]
    assert (await sticky.call("POST", "/turn", {**key, "enabled": True}))[1]["enabled"] is True
    assert sticky.texts == ["Hi", "Changed while off"]
    assert (await sticky.call("POST", "/delete", key))[1] == {"channel": "general"}
    assert sticky.texts == ["Hi"] and await sticky.store.all() == []
    await sticky.say()
    assert sticky.texts == ["Hi", "Hi"]
    assert (await sticky.call("POST", "/delete", key))[0] == 404
    assert (await sticky.call("POST", "/turn", {**key, "enabled": True}))[0] == 404


async def test_overview(sticky):
    gone = sticky.add_channel("gone")
    await sticky.save(gone)
    await sticky.save()
    sticky.guild.channels.remove(gone)
    sticky.channel.deny(sticky.guild.me, "embed_links")
    _, body = await sticky.call("GET", "/overview")
    assert [entry["channel"] for entry in body["stickies"]] == ["general", None]
    assert body["stickies"][0]["problem"] is None and "no longer exists" in body["stickies"][1]["problem"]
    assert body["channels"] == [{"id": str(sticky.channel.id), "name": "general", "category": "",
                                 "missing": ["Embed Links"]}]
    status, _ = await sticky.call("POST", "/delete", {"channel_id": str(gone.id)})
    assert status == 200

    sticky.bot.online.clear()
    _, body = await sticky.call("GET", "/overview")
    assert body["connected"] is False and body["channels"] == []
    body = {"channel_id": str(sticky.channel.id), "sticky": {"text": "x"}}
    assert (await sticky.call("POST", "/save", body))[0] == 503


async def test_bad_input(sticky):
    for values in (
        {"text": " "}, {"text": 1}, {"text": "x" * 1901}, {"text": "\ud800"}, {"style": "x"}, {"style": []},
        {"style": "card", "colour": "red"}, {"style": "card", "image": "http://example.com/a.png"},
        {"style": "card", "title": "x" * 257}, {"after": 0}, {"after": True}, {"after": 101}, {"after": "1"},
        {"wait": 4}, {"wait": 2**70}, {"wait": None}, {"bots": 1},
    ):
        body = {"channel_id": str(sticky.channel.id), "sticky": {"text": "x"} | values}
        status, answer = await sticky.call("POST", "/save", body)
        assert status == 400 and answer["message"], values
    category = sticky.guild.category("Info")
    for channel in (sticky.channel.id, "1", "²", "9" * 19, "9" * 30, None, str(category.id)):
        assert (await sticky.call("POST", "/save", {"channel_id": channel, "sticky": {"text": "x"}}))[0] == 400
    key = {"channel_id": str(sticky.channel.id)}
    assert (await sticky.call("POST", "/save", {**key, "sticky": []}))[0] == 400
    assert (await sticky.call("POST", "/save", {**key, "sticky": {"text": "x"}, "new": 1}))[0] == 400
    assert (await sticky.call("POST", "/turn", {**key, "enabled": 1}))[0] == 400
    assert (await sticky.call("POST", "/save", data=b"{"))[0] == 400
    assert (await sticky.call("POST", "/save", data=b"x" * 70_000))[0] == 413
    sticky.channel.deny(sticky.guild.me, "send_messages")
    assert (await sticky.call("POST", "/save", {**key, "sticky": {"text": "x"}}))[0] == 403
    assert await sticky.store.all() == [] and sticky.texts == []


async def test_simultaneous_requests(sticky):
    body = {"channel_id": str(sticky.channel.id), "sticky": {"text": "x"}, "new": True}
    answers = await asyncio.gather(*(sticky.call("POST", "/save", body) for _ in range(5)))
    assert sorted(status for status, _ in answers) == [200] + [409] * 4 and sticky.texts == ["x"]
    vars(__import__(type(sticky.service).__module__, fromlist=["x"]))["MAX_STICKIES"] = 2
    channels = [sticky.add_channel(f"c{number}") for number in range(3)]
    answers = await asyncio.gather(
        *(sticky.call("POST", "/save", {**body, "channel_id": str(channel.id)}) for channel in channels))
    assert sorted(status for status, _ in answers) == [200, 400, 400]


# ------------------------------------------------------------------- commands

async def test_commands(sticky):
    assert "none yet" in (await sticky.command("list")).last
    assert "Write a message" in await sticky.write()
    assert "stays at the bottom" in await sticky.write(text="One\nTwo", messages=5, seconds=30)
    spec = sticky.service.stickies[sticky.channel.id].spec
    assert (spec["style"], spec["after"], spec["wait"]) == ("text", 5, 30) and sticky.texts == ["One\nTwo"]
    form = (await sticky.command("write")).modal
    assert form.text.default == "One\nTwo"
    await sticky.write(title="Title", text="Three")   # Keeps the other choices.
    spec = sticky.service.stickies[sticky.channel.id].spec
    assert (spec["style"], spec["after"]) == ("card", 5) and sticky.channel.messages[-1].embed.title == "Title"
    assert "Title" in (await sticky.command("list")).last
    assert "is off" in (await sticky.command("off")).last and sticky.channel.messages == []
    assert "/sticky on" in await sticky.write(text="Four")
    assert "is on" in (await sticky.command("on")).last and len(sticky.channel.messages) == 1
    sticky.channel.send_error = fakes.forbidden()
    assert "could not be posted" in await sticky.write(text="Five")
    assert "Deleted" in (await sticky.command("delete")).last
    assert "no sticky" in (await sticky.command("delete")).last


async def test_commands_respect_permissions(sticky):
    for name in ("write", "on", "off", "delete", "list"):
        assert "Manage Server" in (await sticky.command(name, sticky.member)).last
    sticky.channel.deny(sticky.staff, "send_messages")
    assert "cannot write" in (await sticky.command("write")).last
    thread = fakes.Thread(sticky.channel, "thread", discord.ChannelType.public_thread, True)
    assert "text channels" in (await sticky.command("write", channel=thread)).last


async def test_long_lists_fit_in_one_message(sticky):
    for number in range(40):
        await sticky.save(sticky.add_channel(f"c{number}"), text="x" * 100)
    answer = (await sticky.command("list")).last
    assert len(answer) <= 2000 and "more on the dashboard" in answer


async def test_open_forms_end_with_the_plugin(sticky):
    form = (await sticky.command("write")).modal
    await sticky.doppler.registry.unload("sticky")
    assert form.is_finished()
    form.heading._value, form.text._value = "", "late"
    interaction = fakes.Interaction(sticky.staff, sticky.channel)
    with pytest.raises(Exception, match="restarting"):
        await form.on_submit(interaction)
    await sticky.load()
