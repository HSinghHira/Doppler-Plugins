"""Auto React: which messages get reactions, adding and removing them, commands and the page's endpoints."""

import asyncio
import importlib
import json
import time
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

from dopplerbot.plugins import endpoints

FULL = {"emojis": ["👍"], "everywhere": True}


def refusal(kind, status, code):
    return kind(SimpleNamespace(status=status, reason="fake"), {"code": code, "message": "fake"})


class Forum(discord.ForumChannel):
    category = None
    _type = discord.ChannelType.forum.value
    permissions_for = fakes.TextChannel.permissions_for

    def __init__(self, guild, name):
        self.guild, self.id, self.name, self.category_id, self.denied = guild, fakes.next_id(), name, None, {}


class Emoji:
    available = True

    def __init__(self, name):
        self.id, self.name, self.url = fakes.next_id(), name, f"https://cdn.discordapp.com/emojis/{name}.png"

    def __str__(self):
        return f"<:{self.name}:{self.id}>"


class Message(fakes.Message):
    """Discord's side of one message: its reactions, and what it refuses."""

    poll = application_id = None
    message_snapshots = ()
    type = discord.MessageType.default

    def __init__(self, harness, channel, text, author):
        super().__init__(channel, text)
        self.harness, self.author, self.guild = harness, author, channel.guild
        self.reactions, self.refuse = [], {}

    async def add_reaction(self, emoji):
        await asyncio.sleep(0)
        if self not in self.channel.messages:
            raise refusal(discord.NotFound, 404, 10008)
        if error := self.refuse.get(emoji):
            raise error
        self.reactions.append(emoji)


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.party = Emoji("party")
        self.guild.emojis, self.guild.name = [self.party], "Testing"
        self.general, self.media = self.guild.channel("general"), self.guild.channel("media")
        self.staff = fakes.Member(self.guild, "Alex", manage_guild=True)
        self.member = fakes.Member(self.guild, "Kim")
        self.guild.me.bot = True
        self.remove_error = None

        def partial(channel, message_id):
            async def remove_reaction(emoji, who):
                assert who is self.guild.me
                if self.remove_error:
                    raise self.remove_error
                message = await channel.fetch_message(message_id)
                message.reactions.remove(emoji)
            return SimpleNamespace(remove_reaction=remove_reaction)

        for kind in (fakes.TextChannel, fakes.Thread):
            doppler.patch.setattr(kind, "get_partial_message", partial, raising=False)

    plugin = property(lambda self: self.doppler.registry.loaded["autoreact"].instance)
    service = property(lambda self: self.plugin.service)
    cog = property(lambda self: self.bot.get_cog("AutoReactCog"))

    async def load(self):
        assert await self.doppler.registry.load("autoreact"), self.doppler.registry.errors
        return self

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/autoreact{path}", **options) as response:
            return response.status, await response.json()

    async def rule(self, *channels, **values):
        """Save a rule through the page, for these channels or the whole server."""
        where = {"channels": [str(c.id) for c in channels]} if channels else {"everywhere": True}
        status, answer = await self.call("POST", "/save", {"id": None, "rule": {"emojis": ["👍"], **where, **values}})
        assert status == 200, answer
        return answer["id"]

    async def done(self):
        async with asyncio.timeout(5):
            while self.service._workers:  # noqa: ASYNC110
                await asyncio.sleep(0.001)

    async def say(self, text="Hi", channel=None, author=None, wait=True, **values):
        message = Message(self, channel or self.general, text, author or self.member)
        for key, value in values.items():
            setattr(message, key, value)
        message.channel.messages.append(message)
        await self.cog.on_message(message)
        if wait:
            await self.done()
        return message

    async def reactions(self, *args, **values):
        return (await self.say(*args, **values)).reactions

    async def command(self, name, user=None, channel=None, **arguments):
        command = {c.qualified_name: c for c in self.cog.walk_app_commands()}[f"auto-react {name}"]
        interaction = fakes.Interaction(user or self.staff, channel or self.general)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(self.cog, interaction, **arguments)
        except Exception as error:
            await self.cog.cog_app_command_error(interaction, error)
        return interaction.last

    async def rules(self):
        return (await self.call("GET", "/overview"))[1]["rules"]


@pytest.fixture
async def react(doppler, http, monkeypatch):
    doppler.install(ROOT / "autoreact")
    doppler.patch = monkeypatch
    return await Harness(doppler, http).load()


@pytest.fixture
def rules(react):
    return importlib.import_module(type(react.service).__module__.rpartition(".")[0] + ".rules")


def picture(name="cat.png", kind="image/png"):
    return SimpleNamespace(filename=name, content_type=kind)


# ------------------------------------------------------------------- matching


async def test_reacts_in_the_chosen_channel_only(react):
    await react.rule(react.media, emojis=["❤️", "🔥", str(react.party)])
    assert await react.reactions(channel=react.media) == ["❤️", "🔥", str(react.party)]
    assert await react.reactions() == []


async def test_category_stands_for_its_channels(react):
    place = react.guild.category("Fun")
    react.media.category, react.media.category_id = place, place.id
    await react.rule(place)
    assert await react.reactions(channel=react.media) == ["👍"]
    assert await react.reactions() == []


async def test_left_out_channel(react):
    await react.rule(**{"except": [str(react.media.id)]})
    assert await react.reactions() == ["👍"]
    assert await react.reactions(channel=react.media) == []


@pytest.mark.parametrize(("text", "files", "values", "expected"), [
    ("Hi", (), {}, {"text"}),
    ("", (), {}, set()),
    ("see https://example.com", (), {}, {"links"}),
    ("https://tenor.com/view/cat-1", (), {}, {"pictures"}),
    ("https://nottenor.com/view", (), {}, {"links"}),
    ("http://[broken", (), {}, {"text"}),
    ("", [picture()], {}, {"pictures"}),
    ("", [picture("a.MP4", None)], {}, {"pictures"}),
    ("", [picture("a.pdf", "application/pdf")], {}, {"files"}),
    ("", [picture("a", None)], {}, {"files"}),
    ("Which?", (), {"poll": object()}, {"polls"}),
    ("", (), {"stickers": [object()]}, {"stickers"}),
])
async def test_kinds_of_messages(react, rules, text, files, values, expected):
    message = Message(react, react.general, text, react.member)
    message.attachments = list(files)
    for key, value in values.items():
        setattr(message, key, value)
    assert rules.facts_of(message).kinds == expected


async def test_only_pictures(react):
    await react.rule(react.media, what=["pictures"])
    assert await react.reactions("Nice!", react.media) == []
    assert await react.reactions("", react.media, attachments=[picture()]) == ["👍"]
    forwarded = SimpleNamespace(content="", attachments=[picture()], stickers=[])
    assert await react.reactions("", react.media, message_snapshots=[forwarded]) == ["👍"]


async def test_words(react):
    await react.rule(words=["GG", "well done", "c++", "🎂"])
    for text in ("gg", "GG!", "so gg, wp", "Well   done Kim", "I like C++.", "yay🎂yay"):
        assert await react.reactions(text) == ["👍"], text
    for text in ("egg", "ggs", "well, done", "", "c"):
        assert await react.reactions(text) == [], text
    await react.rule(words=["egg"], whole=False, emojis=["🥚"])
    assert await react.reactions("eggs") == ["🥚"]


async def test_kind_and_word_are_both_needed(react):
    await react.rule(what=["links"], words=["sale"])
    assert await react.reactions("sale") == []
    assert await react.reactions("https://example.com/") == []
    assert await react.reactions("A sale: https://example.com/") == ["👍"]


async def test_whose_messages(react):
    vip, muted = react.guild.role("VIP"), react.guild.role("Muted")
    await react.rule(roles=[str(vip.id)], without=[str(muted.id)])
    assert await react.reactions() == []
    react.member.roles = [vip]
    assert await react.reactions() == ["👍"]
    react.member.roles = [vip, muted]
    assert await react.reactions() == []


async def test_bots_webhooks_and_own_messages(react):
    other = fakes.Member(react.guild, "Other bot")
    other.bot = True
    await react.rule()
    assert await react.reactions(author=other) == []
    assert await react.reactions(webhook_id=5) == []
    await react.rule(who="bots", emojis=["🤖"])
    assert await react.reactions(author=other) == ["🤖"]
    assert await react.reactions(webhook_id=5) == ["🤖"]
    assert await react.reactions() == ["👍"]
    # Panels, polls, tickets and other messages of this bot, also through a webhook of its own.
    assert await react.reactions(author=react.guild.me) == []
    react.bot._connection.application_id = 77
    assert await react.reactions(webhook_id=5, application_id=77) == []


async def test_replies_and_notices(react):
    await react.rule(replies=False)
    assert await react.reactions(type=discord.MessageType.reply) == []
    await react.rule(emojis=["💬"])
    assert await react.reactions(type=discord.MessageType.reply) == ["💬"]
    assert await react.reactions(type=discord.MessageType.pins_add) == []
    assert await react.reactions(type=discord.MessageType.new_member) == []


async def test_threads_and_forums(react):
    forum = Forum(react.guild, "ideas")
    react.guild.channels.append(forum)
    post = fakes.Thread(forum, "An idea", discord.ChannelType.public_thread, True)
    private = fakes.Thread(react.general, "Ticket", discord.ChannelType.private_thread, True)
    for thread in (post, private):
        thread.parent_id = thread.parent.id
    await react.rule(forum, react.general)
    assert await react.reactions(channel=post, id=post.id) == ["👍"], "the first message of a post"
    assert await react.reactions(channel=post) == []
    await react.rule(threads=True, emojis=["🧵"])
    assert await react.reactions(channel=post) == ["🧵"]
    assert await react.reactions(channel=private) == [], "never in private threads, such as tickets"


async def test_several_rules(react):
    await react.rule(emojis=["👍", "❤️"])
    await react.rule(emojis=["❤", "🔥"])
    assert await react.reactions() == ["👍", "❤️", "🔥"], "the same emoji is added once"
    await react.plugin.settings.set("several", "first")
    assert await react.reactions() == ["👍", "❤️"]


async def test_at_most_twenty(react, rules):
    emojis = [chr(0x1F600 + number) for number in range(25)]
    await react.rule(emojis=emojis[:20])
    await react.rule(emojis=emojis[20:])
    assert len(await react.reactions()) == 20


async def test_random_choice_chance_and_pause_between(react, monkeypatch):
    module = importlib.import_module(type(react.service).__module__)
    await react.rule(emojis=["1️⃣", "2️⃣", "3️⃣"], pick=2)
    found = await react.reactions()
    assert len(found) == 2 and found == sorted(found), "the order stays"
    await react.service.delete((await react.rules())[0]["id"])

    rule_id = await react.rule(chance=25)
    monkeypatch.setattr(module.random, "random", lambda: 0.25)
    assert await react.reactions() == []
    monkeypatch.setattr(module.random, "random", lambda: 0.24)
    assert await react.reactions() == ["👍"]

    await react.call("POST", "/save", {"id": rule_id, "rule": {**FULL, "every": 60}})
    assert await react.reactions() == ["👍"]
    assert await react.reactions() == []
    assert await react.reactions(channel=react.media) == ["👍"], "each channel counts by itself"
    react.service._cooling = {key: 0 for key in react.service._cooling}
    assert await react.reactions() == ["👍"]


async def test_turned_off_paused_and_the_role_without_reactions(react):
    rule_id = await react.rule()
    await react.call("POST", "/turn", {"id": rule_id, "enabled": False})
    assert await react.reactions() == []
    await react.call("POST", "/turn", {"id": rule_id, "enabled": True})
    await react.plugin.settings.set("active", False)
    assert await react.reactions() == []
    await react.plugin.settings.set("active", True)
    quiet = react.guild.role("Quiet")
    await react.plugin.settings.set("ignored_role_id", quiet.id)
    assert await react.reactions() == ["👍"]
    react.member.roles = [quiet]
    assert await react.reactions() == []
    react.member.roles = []

    await react.service.pause(react.general.id, 1)
    assert await react.reactions() == []
    assert await react.reactions(channel=react.media) == ["👍"]
    await react.plugin.settings.set("paused", json.dumps({str(react.general.id): time.time() - 1}))
    assert await react.reactions() == ["👍"], "the pause is over"


# ------------------------------------------------------- adding and removing


async def test_refusals(react):
    await react.rule(emojis=["👍", "🔥", "🎉"])

    async def attempt(error):
        message = Message(react, react.general, "Hi", react.member)
        message.refuse = {"🔥": error}
        react.general.messages.append(message)
        await react.cog.on_message(message)
        await react.done()
        return message.reactions, (await react.rules())[0]["problems"]

    found, problems = await attempt(refusal(discord.HTTPException, 400, 10014))
    assert found == ["👍", "🎉"] and "does not know the emoji 🔥" in problems[0]
    found, problems = await attempt(refusal(discord.Forbidden, 403, 90001))
    assert found == ["👍"] and len(problems) == 1, "the author has blocked the bot"
    found, problems = await attempt(refusal(discord.Forbidden, 403, 50013))
    assert found == ["👍"] and "did not allow the bot to react in #general" in problems[-1]
    found, _ = await attempt(refusal(discord.HTTPException, 400, 30010))
    assert found == ["👍"]
    assert await react.reactions() == ["👍", "🔥", "🎉"]
    assert (await react.rules())[0]["problems"] == [], "problems go away once it works"


async def test_deleted_before_the_reaction(react, caplog):
    await react.rule(remove=5)
    message = Message(react, react.general, "Hi", react.member)
    await react.cog.on_message(message)      # Never in the channel, as if a filter had deleted it.
    await react.done()
    assert message.reactions == [] and await react.service.store.next_due() is None
    assert (await react.rules())[0]["messages"] == 0
    assert not [record for record in caplog.records if record.levelname in ("WARNING", "ERROR")]


async def test_busy_channel_leaves_messages_out(react):
    await react.rule()
    messages = [await react.say(wait=False) for _ in range(5)]
    module = importlib.import_module(type(react.service).__module__)
    react.doppler.patch.setattr(module, "MAX_WAITING", 1)
    gate = asyncio.Event()

    async def slow(emoji):
        await gate.wait()

    await react.done()
    assert all(message.reactions == ["👍"] for message in messages)
    await react.say(wait=False, add_reaction=slow)
    while react.service._waiting[react.general.id]:  # noqa: ASYNC110
        await asyncio.sleep(0)
    second, third = await react.say(wait=False), await react.say(wait=False)
    gate.set()
    await react.done()
    assert second.reactions == ["👍"] and third.reactions == []


async def test_reactions_go_away(react):
    await react.rule(emojis=["🆕"], remove=60)
    await react.rule(emojis=["👍"])
    message = await react.say()
    assert message.reactions == ["🆕", "👍"]
    store = react.service.store
    assert 3500 < await store.next_due() - time.time() <= 3600
    await react.service._remove_due()
    assert message.reactions == ["🆕", "👍"]

    await store.db.execute("UPDATE removals SET due = 1")
    react.remove_error = refusal(discord.DiscordServerError, 503, 0)
    await react.service._remove_due()
    assert message.reactions == ["🆕", "👍"] and await store.next_due() > time.time() + 200, "tried again later"
    react.remove_error = None
    # After a restart, from the database.
    await store.db.execute("UPDATE removals SET due = 1")
    await react.doppler.registry.unload("autoreact")
    await react.load()
    async with asyncio.timeout(5):
        while message.reactions != ["👍"]:  # noqa: ASYNC110
            await asyncio.sleep(0.001)
    await fakes.settle(react.doppler.registry)
    assert await react.service.store.next_due() is None


async def test_one_that_stays_wins(react):
    await react.rule(remove=5)
    await react.rule()
    await react.say()
    assert await react.service.store.next_due() is None


async def test_removal_is_given_up_when_it_cannot_work(react):
    await react.rule(remove=5)
    store = react.service.store
    for error in (fakes.forbidden(), fakes.not_found(), refusal(discord.HTTPException, 400, 50083)):
        await react.say()
        await store.db.execute("UPDATE removals SET due = 1")
        react.remove_error = error
        await react.service._remove_due()
        assert await store.next_due() is None
    first, second = await react.say(), await react.say()
    await react.cog.on_raw_message_delete(SimpleNamespace(message_id=first.id))
    await react.cog.on_raw_bulk_message_delete(SimpleNamespace(message_ids={second.id}))
    assert await store.next_due() is None


# ------------------------------------------------------------------ the page


async def test_overview_and_editing(react):
    first, second = await react.rule(name="One"), await react.rule(react.media, name="Two")
    await react.say(channel=react.media)
    status, found = await react.call("GET", "/overview")
    assert status == 200 and [rule["messages"] for rule in found["rules"]] == [1, 1]
    assert {channel["id"] for channel in found["channels"]} == {str(react.general.id), str(react.media.id)}
    assert found["emojis"][0]["text"] == str(react.party)

    await react.call("POST", "/move", {"id": second, "by": -1})
    await react.call("POST", "/move", {"id": second, "by": -1})
    assert [rule["name"] for rule in await react.rules()] == ["Two", "One"]
    status, _ = await react.call("POST", "/save", {"id": first, "rule": {**FULL, "name": "New", "emojis": [":party:"]}})
    assert status == 200 and (await react.rules())[1]["emojis"] == [str(react.party)]
    assert (await react.call("POST", "/delete", {"id": first}))[0] == 200
    assert (await react.call("POST", "/delete", {"id": first}))[0] == 404
    assert (await react.call("POST", "/save", {"id": first, "rule": FULL}))[0] == 404
    await react.call("POST", "/delete", {"id": second})
    assert await react.plugin.settings.get("rules") == ""


@pytest.mark.parametrize("change", [
    {"emojis": []}, {"emojis": ["hello"]}, {"emojis": [5]}, {"emojis": "👍"}, {"emojis": [":nope:"]},
    {"emojis": ["<:foreign:123456789012345678>"]}, {"emojis": [chr(0x1F600 + n) for n in range(21)]},
    {"everywhere": False}, {"everywhere": 1}, {"everywhere": False, "channels": ["1"]},
    {"everywhere": False, "channels": [123456789012345678]}, {"roles": ["x"]}, {"what": ["videos"]}, {"what": [[]]},
    {"who": "nobody"}, {"who": []}, {"words": ["x" * 61]}, {"words": [1]}, {"words": ["a\ud800"]},
    {"words": ["x"] * 101},
    {"chance": 0}, {"chance": 101}, {"chance": True}, {"every": -1}, {"remove": 200000}, {"pick": 1.5},
    {"name": "x" * 61}, {"name": None}, {"enabled": "yes"},
])
async def test_bad_rules(react, change):
    status, answer = await react.call("POST", "/save", {"id": None, "rule": {**FULL, **change}})
    assert status == 400 and answer["message"]
    assert await react.rules() == []


async def test_bad_requests(react):
    for path in ("/save", "/turn", "/move", "/delete", "/pause", "/resume", "/try"):
        for body in ([], {}, {"id": 5}, {"channel_id": 5}):
            assert (await react.call("POST", path, body))[0] == 400, path
        assert (await react.call("POST", path, data=b"{"))[0] == 400
        assert (await react.call("POST", path, data=b"x" * 70000))[0] == 413
    rule_id = await react.rule()
    assert (await react.call("POST", "/turn", {"id": rule_id, "enabled": 1}))[0] == 400
    assert (await react.call("POST", "/move", {"id": rule_id, "by": True}))[0] == 400
    channel = {"channel_id": str(react.general.id)}
    for hours in (-1, True, "1", 721):
        assert (await react.call("POST", "/pause", {**channel, "hours": hours}))[0] == 400
    assert (await react.call("POST", "/pause", {"channel_id": "123456789012345678"}))[0] == 404
    for bad in ({"text": 1}, {"kinds": ["links"]}, {"kinds": "x"}, {"who": 1}, {"who": "x"},
                {"reply": 1}):
        assert (await react.call("POST", "/try", {**channel, **bad}))[0] == 400


async def test_trying(react):
    await react.rule(words=["gg"], name="Game", chance=50)
    await react.rule(react.media, what=["pictures"])
    channel = {"channel_id": str(react.general.id)}
    _, found = await react.call("POST", "/try", {**channel, "text": "gg"})
    assert found["general"] is None and found["rules"][0]["reason"] is None
    assert found["rules"][0]["notes"] == ["with a chance of 50 %"]
    assert found["rules"][1]["reason"] == "It is for other channels."
    _, found = await react.call("POST", "/try", {"channel_id": str(react.media.id), "kinds": ["pictures"]})
    assert [rule["reason"] is None for rule in found["rules"]] == [False, True]
    assert react.general.messages == react.media.messages == []
    role = react.guild.role("Team")
    await react.rule(roles=[str(role.id)])
    for who, fits in ((str(role.id), True), ("", False), ("bot", False)):
        _, found = await react.call("POST", "/try", {**channel, "who": who})
        assert (found["rules"][2]["reason"] is None) is fits
    await react.plugin.settings.set("ignored_role_id", role.id)
    assert "never get" in (await react.call("POST", "/try", {**channel, "who": str(role.id)}))[1]["general"]
    await react.call("POST", "/pause", {**channel, "hours": 0})
    assert "paused" in (await react.call("POST", "/try", channel))[1]["general"]
    await react.call("POST", "/resume", channel)
    assert (await react.call("GET", "/overview"))[1]["paused"] == []


async def test_problems(react):
    await react.rule(react.general, react.media, emojis=[str(react.party)], roles=[str(fakes.next_id())])
    react.guild.emojis = []
    react.general.deny(react.guild.me, "add_reactions")
    react.guild.channels.remove(react.media)
    text = " ".join((await react.rules())[0]["problems"])
    for part in (":party:", "One of its channels was deleted", "Add Reactions in #general", "fits nobody"):
        assert part in text, part


async def test_settings_are_on_the_page(react):
    (entry,) = await react.doppler.registry.describe()
    assert [field for field in entry["settings_schema"] if not field.get("hidden")] == []
    status, answer = await react.call("PUT", "/settings", {"values": {"several": "first"}})
    assert status == 200 and [field["key"] for field in answer["fields"]] == ["active", "several", "ignored_role_id"]
    assert (await react.call("PUT", "/settings", {"values": {"rules": "[]"}}))[0] == 400


async def test_damaged_lists_do_no_harm(react):
    for text in ("{", "5", "[1]", "null"):
        await react.plugin.settings.set("rules", text)
        await react.plugin.settings.set("paused", text)
        assert await react.rules() == [] and await react.reactions() == []


# ------------------------------------------------------------------ commands


async def test_commands(react):
    answer = await react.command("add", emojis="👍, :party:", words="gg, well done")
    assert answer.startswith("✅") and str(react.party) in answer
    (rule,) = await react.rules()
    assert rule["channels"] == [str(react.general.id)] and rule["words"] == ["gg", "well done"]
    assert "not an emoji" in await react.command("add", emojis="hello")
    assert "🟢 1. 👍" in await react.command("list")
    (choice,) = await react.cog._rules(None, "👍")
    assert choice.value == rule["id"]
    assert "turned off" in await react.command("turn", rule=rule["id"], on=False)
    assert "turned on" in await react.command("turn", rule=rule["id"], on=True)
    assert "No reactions are added" in await react.command("pause", hours=2)
    assert "is paused until" in await react.command("list")
    assert "again" in await react.command("resume")
    assert "not paused" in await react.command("resume")
    assert "deleted" in await react.command("delete", rule=rule["id"])
    assert "does not exist" in await react.command("delete", rule=rule["id"])
    assert "no rules yet" in await react.command("list")


async def test_commands_need_manage_server(react):
    for name, arguments in (("add", {"emojis": "👍"}), ("list", {}), ("pause", {}), ("resume", {}),
                            ("delete", {"rule": "x"}), ("turn", {"rule": "x", "on": True}), ("why", {"link": "x"})):
        assert "Manage Server" in await react.command(name, react.member, **arguments), name
    assert await react.rules() == []


async def test_in_a_thread(react):
    thread = fakes.Thread(react.general, "Talk", discord.ChannelType.public_thread, True)
    thread.parent_id = react.general.id
    await react.command("add", channel=thread, emojis="👍")
    (rule,) = await react.rules()
    assert rule["channels"] == [str(react.general.id)] and rule["threads"]
    assert await react.reactions(channel=thread) == ["👍"]
    await react.command("pause", channel=thread)
    assert await react.reactions(channel=thread) == []


async def test_why(react):
    def link(message):
        return f"https://discord.com/channels/{react.guild.id}/{message.channel.id}/{message.id}"

    assert "no rules yet" in await react.command("why", link=link(await react.say()))
    await react.rule(words=["gg"])
    assert "None of its words" in await react.command("why", link=link(await react.say("Hi")))
    assert "it fits" in await react.command("why", link=link(await react.say("gg")))
    own = await react.say("gg", author=react.guild.me)
    assert "message of this bot" in await react.command("why", link=link(own))
    for bad in ("x", "https://discord.com/channels/123456789012345678/123456789012345678/123456789012345678"):
        assert "link of a message" in await react.command("why", link=bad)
    react.general.deny(react.staff, "view_channel")
    assert "cannot see" in await react.command("why", link=link(own)), "no peeking into hidden channels"


# ----------------------------------------------------- loading and neighbours


async def test_reloads_keep_everything(react):
    await react.rule()
    for _ in range(2):
        assert await react.doppler.registry.unload("autoreact")
        assert endpoints.declared() == [] and react.bot.tree.get_commands() == []
        await react.load()
    assert await react.reactions() == ["👍"]


async def test_stops_while_reacting(react):
    await react.rule(emojis=["👍", "🔥"])
    gate = asyncio.Event()
    message = Message(react, react.general, "Hi", react.member)
    added = []

    async def slow(emoji):
        await gate.wait()
        added.append(emoji)

    message.add_reaction = slow
    await react.cog.on_message(message)
    await asyncio.sleep(0.01)
    unloading = asyncio.create_task(react.doppler.registry.unload("autoreact"))
    await asyncio.sleep(0.01)
    gate.set()
    assert await unloading and added == ["👍"]


async def test_untrusted_source_still_reacts(doppler, http, monkeypatch):
    doppler.set_trusted(False)
    doppler.install(ROOT / "autoreact")
    doppler.patch = monkeypatch
    react = await Harness(doppler, http).load()
    assert (await react.call("GET", "/overview"))[0] == 404
    assert (await react.command("add", emojis="👍")).startswith("✅")
    assert await react.reactions() == ["👍"]


async def test_reactions_do_not_count_for_reaction_roles_or_starboard(react):
    """Discord tells every plugin about the bot's own reactions, too."""
    for name in ("reactionroles", "starboard"):
        react.doppler.install(ROOT / name)
        assert await react.doppler.registry.load(name), react.doppler.registry.errors
    message = await react.say()
    payload = SimpleNamespace(guild_id=react.guild.id, user_id=react.guild.me.id, member=react.guild.me,
                              channel_id=react.general.id, message_id=message.id, emoji="⭐")
    for listener in react.bot.extra_events["on_raw_reaction_add"]:
        await listener(payload)
    assert react.doppler.registry.loaded["starboard"].instance.service._waiting == {}


async def test_server_backup_points_rules_at_restored_channels(react):
    await react.rule(react.general)
    react.doppler.install(ROOT / "serverbackup")
    assert await react.doppler.registry.load("serverbackup"), react.doppler.registry.errors
    backup = react.doppler.registry.loaded["serverbackup"].instance
    module = importlib.import_module(type(backup).__module__.rpartition(".")[0] + ".neighbours")
    await module.Neighbours(react.bot, backup.log).repoint({react.general.id: react.media.id})
    assert await react.reactions() == []
    assert await react.reactions(channel=react.media) == ["👍"]
