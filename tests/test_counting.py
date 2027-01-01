"""Counting Game: reading numbers, playing, catching up, commands and the page's endpoints."""

import asyncio
import importlib
import json
from datetime import timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

RULE = "Until then, nobody can play."


class Message:
    type = discord.MessageType.default
    webhook_id = None

    def __init__(self, channel, author, content, message_id):
        self.channel, self.author, self.content, self.id = channel, author, content, message_id
        self.guild = channel.guild
        self.reactions, self.deleted = [], False

    async def add_reaction(self, emoji):
        await asyncio.sleep(0)
        if self.channel.react_error:
            raise self.channel.react_error
        self.reactions.append(emoji)

    async def delete(self):
        self.deleted = True


class Channel(fakes.TextChannel):
    react_error = history_error = None
    last_message_id = None

    def __init__(self, guild, name):
        super().__init__(guild, name)
        self.written, self.said, self.brief = [], [], []

    async def send(self, content=None, *, embed=None, allowed_mentions=None, delete_after=None):
        await asyncio.sleep(0)
        if self.send_error:
            raise self.send_error
        if content:
            assert allowed_mentions.to_dict() == {"parse": []}
        self.said.append(content or embed)
        self.brief.append(delete_after)

    async def history(self, *, limit, after, before, oldest_first):
        assert oldest_first
        await asyncio.sleep(0)
        if self.history_error:
            raise self.history_error
        found = [m for m in self.written if (not after or m.id > after.id) and (not before or m.id < before.id)]
        for message in found[:limit]:
            yield message


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.channel = self.add_channel("counting")
        self.a, self.b, self.staff = (fakes.Member(self.guild, n) for n in ("Ann_a", "Bo", "Sam"))
        self.staff.guild_permissions = discord.Permissions(manage_guild=True, manage_messages=True)
        self.guild.members = [self.a, self.b, self.staff]
        self.clock = discord.utils.utcnow()

    plugin = property(lambda self: self.doppler.registry.loaded["counting"].instance)
    service = property(lambda self: self.plugin.service)
    count = property(lambda self: self.service.state.count)
    said = property(lambda self: self.channel.said)

    def add_channel(self, name):
        self.guild.channels.append(Channel(self.guild, name))
        return self.guild.channels[-1]

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    def write(self, author, content, after=10, channel=None):
        """A message the bot has not heard of yet, `after` seconds after the previous one."""
        self.clock += timedelta(seconds=after)
        channel = channel or self.channel
        message_id = discord.utils.time_snowflake(self.clock) + fakes.next_id() % 999
        message = Message(channel, author, str(content), message_id)
        channel.written.append(message)
        channel.last_message_id = message.id
        return message

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events[f"on_{name}"]:
            await listener(*arguments)

    async def say(self, author, content, after=10, channel=None):
        message = self.write(author, content, after, channel)
        await self.event("message", message)
        return message

    async def reach(self, number):
        for n in range(self.count + 1, number + 1):
            await self.say(self.a if n % 2 else self.b, n)
        assert self.count == number

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/counting{path}", **options) as response:
            return response.status, await response.json()

    async def overview(self):
        status, body = await self.call("GET", "/overview")
        assert status == 200
        json.dumps(body, allow_nan=False)
        return body

    async def command(self, name, user, *args, channel=None):
        cog = self.bot.get_cog("CountingCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user, channel or self.channel)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, *args)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


async def settle():
    for _ in range(40):
        await asyncio.sleep(0.001)


@pytest.fixture
async def game(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "counting")
    assert await doppler.registry.load("counting"), doppler.registry.errors
    await harness.set(channel_id=harness.channel.id)
    await settle()
    return harness


@pytest.fixture
def numbers(game):
    return importlib.import_module(type(game.plugin).__module__.rpartition(".")[0] + ".numbers")


# ------------------------------------------------------------------- numbers

@pytest.mark.parametrize(("text", "result"), [
    ("42", (42, True)), (" 42\n", (42, True)), ("1,000", (1000, True)), ("1.234.567", (1234567, True)),
    ("6*7", (42, False)), ("6\\*7", (42, False)), ("(5+3)^2", (64, False)), ("2+3×4", (14, False)),
    ("84÷2", (42, False)), ("1/3*126", (42, False)), ("-2^2+46", (42, False)), ("50 - 8", (42, False)),
    ("2^3^2", (512, False)), ("8-4-2", (2, False)), ("-5", (-5, False)),
    ("", None), ("hello", None), ("42 people", None), ("4 2", None), ("42!", None), ("1,00", None), ("1.5", None),
    ("7/2", None), ("1/0", None), ("9^99", None), ("9^9^9^9", None), ("2^-1", None), ("0^0", (1, False)),
    ("(1+2", None), ("1+", None), ("()", None), ("1)", None), ("²", None), ("٤٢", None), ("9" * 17, None),
    ("9" * 16, None), ("(" * 59, None), ("-" * 58 + "1", (1, False)), ("1+" * 40 + "1", None), ("10:30", None),
    ("__import__('os')", None),
])
def test_reading_numbers(numbers, text, result):
    assert numbers.read(text, True) == result


def test_sums_can_be_off(numbers):
    assert numbers.read("6*7", False) is None and numbers.read("42", False) == (42, True)


# ------------------------------------------------------------------- playing

async def test_counting_up(game):
    first = await game.say(game.a, 1)
    assert first.reactions == ["✅"] and game.count == 1
    assert (await game.say(game.b, "1+1")).reactions == ["✅"]
    for chat in ("hello", "3 cheers"):
        assert (await game.say(game.a, chat)).reactions == []
    other = await game.say(game.a, 77, channel=game.add_channel("general"))
    assert other.reactions == [] and game.count == 2 and game.said == []


async def test_a_mistake_loses_the_count(game):
    assert (await game.say(game.a, 5)).reactions == ["1️⃣"]  # Nothing to lose yet.
    await game.reach(12)
    wrong = await game.say(game.a, 14)
    assert wrong.reactions == ["❌"] and game.count == 0
    assert game.said == [f"❌ {game.a.mention} wrote 14, but 13 was next. You made it to **12**, a new record! "
                         "The next number is **1**."]
    # Messages that crossed it do no harm, and anybody may start again.
    assert (await game.say(game.b, 13, after=1)).reactions == ["⏱️"]
    assert (await game.say(game.a, 1)).reactions == ["✅"]
    await game.reach(2)
    await game.say(game.a, 9)
    assert "record" not in game.said[-1]
    await game.reach(12)
    assert (await game.say(game.a, 13)).reactions == ["🏆"]


async def test_the_same_number_at_once_is_forgiven(game):
    await game.reach(3)
    assert (await game.say(game.a, 3, after=2)).reactions == ["⏱️"]
    assert game.count == 3
    assert (await game.say(game.a, 3, after=20)).reactions == ["❌"]
    assert game.count == 0


async def test_simultaneous_messages(game):
    await game.reach(3)
    messages = [game.write(who, 4, after=0) for who in (game.b, game.a, game.staff)]
    await asyncio.gather(*(game.event("message", message) for message in messages))
    assert game.count == 4
    assert sorted(message.reactions[0] for message in messages) == ["⏱️", "⏱️", "✅"]


async def test_wrong_sums_cost_nothing(game):
    await game.reach(3)
    assert (await game.say(game.b, "10/10")).reactions == ["❓"]
    assert game.count == 3


@pytest.mark.parametrize(("mode", "left"), [("reset", 0), ("ten", 110), ("hundred", 100), ("keep", 117)])
async def test_what_a_mistake_costs(game, mode, left):
    await game.set(mistake=mode, milestone=0)
    await game.service.set_next(117)
    await game.say(game.a, 117)
    await game.say(game.b, 999)
    assert game.count == left and f"The next number is **{left + 1}**" in game.said[-1]


async def test_second_chances(game):
    await game.set(chances=2)
    await game.reach(3)
    await game.say(game.b, 9)
    assert "with 1 second chance left" in game.said[-1] and game.count == 3
    assert (await game.overview())["chances"] == {"left": 1, "total": 2}
    await game.say(game.b, 9)
    assert "last second chance" in game.said[-1] and game.count == 3
    await game.say(game.b, 9)
    assert game.count == 0 and (await game.overview())["chances"]["left"] == 2


async def test_turns(game):
    await game.say(game.a, 1)
    for _ in range(3):
        assert (await game.say(game.a, 2)).reactions == ["⏳"]
    assert game.count == 1 and len(game.said) == 1 and "somebody else has to go on" in game.said[0]
    await game.set(turns="allow")
    assert (await game.say(game.a, 2)).reactions == ["✅"]
    await game.set(turns="mistake")
    assert (await game.say(game.a, 3)).reactions == ["❌"]
    assert game.count == 0 and "wrote two numbers in a row. You made it" in game.said[-1]


async def test_pause(game):
    await game.set(pause=10)
    await game.reach(2)
    await game.say(game.a, 9)
    assert (await game.say(game.a, 1, after=61)).reactions == ["⏳"]
    assert "pauses for another 9 minutes" in game.said[-1] and game.count == 0
    assert (await game.say(game.b, 1)).reactions == ["✅"]
    assert (await game.say(game.a, 2, after=600)).reactions == ["✅"]


async def test_milestones_and_reactions(game):
    await game.set(milestone=5)
    await game.reach(5)
    assert game.said == ["🎉 **5!** Well done, everyone. Who writes **6**?"]
    await game.service.set_next(100)
    assert (await game.say(game.a, 100)).reactions == ["💯"]
    await game.set(reactions=False)
    assert (await game.say(game.b, 101)).reactions == [] and game.count == 101


async def test_tidy(game):
    await game.set(tidy=True)
    assert (await game.say(game.a, "hello")).deleted
    assert not (await game.say(game.staff, "hello")).deleted
    assert not (await game.say(game.a, 1)).deleted
    again = await game.say(game.a, 2)
    assert again.deleted and not again.reactions and game.channel.brief[-1]
    assert not (await game.say(game.b, 7)).deleted  # Mistakes stay as evidence.


async def test_bots_and_system_messages_are_left_alone(game):
    await game.set(tidy=True)
    robot = fakes.Member(game.guild, "Robot")
    robot.bot = True
    pin = game.write(game.a, 1)
    pin.type = discord.MessageType.pins_add
    hook = game.write(game.a, 1)
    hook.webhook_id = 5
    for message in (await game.say(robot, 1), hook):
        await game.event("message", message)
        assert not message.deleted
    await game.event("message", pin)
    assert game.count == 0


async def test_deleted_and_edited_numbers(game):
    await game.reach(3)
    last = game.channel.written[-1]
    edit = lambda text: game.event(  # noqa: E731
        "raw_message_edit", SimpleNamespace(message_id=last.id, data={"content": text} if text else {}))
    await edit(None)
    await edit("1+2")
    await game.event("raw_message_delete", SimpleNamespace(message_id=game.channel.written[0].id))
    assert game.said == []
    await edit("4")
    await edit("5")
    await game.event("raw_message_delete", SimpleNamespace(message_id=last.id))
    assert len(game.said) == 1
    assert "**3** was edited. The next number is **4**" in game.said[0]
    await game.reach(4)
    await game.event("raw_bulk_message_delete", SimpleNamespace(message_ids={game.channel.written[-1].id}))
    assert "**4** was deleted" in game.said[-1]
    await game.reach(5)
    await game.set(guard=False)
    await game.event("raw_message_delete", SimpleNamespace(message_id=game.channel.written[-1].id))
    assert len(game.said) == 2


# --------------------------------------------------------------- catching up

async def test_reload_counts_what_was_missed(game):
    await game.reach(3)
    assert await game.doppler.registry.unload("counting")
    for who, text in ((game.b, 4), (game.a, "so quiet"), (game.a, 5), (game.a, 6), (game.b, 7)):
        game.write(who, text)
    assert await game.doppler.registry.load("counting"), game.doppler.registry.errors
    await settle()
    # Ann may not count twice, and nobody could tell Bo. Nothing is lost.
    assert game.count == 5
    assert game.said == ["👋 I was away for a moment. The next number is **6**."]
    await game.say(game.a, 8)
    assert game.count == 5
    await game.event("ready")
    assert len(game.said) == 2
    await game.say(game.b, 6)
    await game.say(game.a, 99)
    assert game.count == 0


async def test_messages_missed_while_disconnected(game):
    await game.reach(3)
    await game.event("disconnect")
    game.write(game.b, 4)
    assert (await game.say(game.a, 5)).reactions == ["✅"]
    assert game.count == 5
    before = list(game.said)
    await game.event("message", game.channel.written[-1])  # Sent twice by Discord.
    assert game.count == 5 and game.said == before


async def test_history_that_cannot_be_read(game):
    await game.reach(3)
    await game.event("disconnect")
    game.channel.history_error = fakes.forbidden()
    await game.say(game.a, 9)
    assert game.count == 3 and "I was away" in game.said[-1]
    await game.say(game.a, 9)
    assert game.count == 0


async def test_a_new_channel_keeps_the_count_and_ignores_its_past(game):
    await game.reach(3)
    new = game.add_channel("numbers")
    for text in (4, 50):
        game.write(game.b, text, channel=new)
    await game.set(channel_id=new.id)
    assert (await game.say(game.b, 4, channel=new)).reactions == ["✅"]
    assert game.count == 4 and new.said == []


async def test_start_before_login(doppler, http):
    harness = Harness(doppler, http)
    doppler.bot.online.clear()
    doppler.install(ROOT / "counting")
    assert await doppler.registry.load("counting"), doppler.registry.errors
    assert await harness.overview() == {"connected": False}
    assert (await harness.call("POST", "/set", {"next": 4}))[0] == 503
    assert "not connected" in await harness.command("counting status", harness.a)


# ------------------------------------------------------------------ problems

async def test_problems(game):
    assert (await game.overview())["problems"] == []
    game.channel.deny(game.guild.me, "add_reactions", "manage_messages", "read_message_history")
    assert (await game.overview())["problems"] == [
        "The bot is missing Read Message History, Add Reactions in #counting."]
    await game.set(tidy=True, reactions=False)
    assert "Read Message History, Manage Messages" in (await game.overview())["problems"][0]
    await game.set(channel_id=game.guild.category("Games").id)
    assert "not a normal text channel" in (await game.overview())["problems"][0]
    await game.set(channel_id=0)
    assert RULE in (await game.overview())["problems"][0]
    assert (await game.call("POST", "/rules"))[0] == 400


async def test_refusals_do_not_stop_the_game(game):
    game.channel.react_error = fakes.forbidden()
    game.channel.send_error = fakes.http_error(discord.HTTPException, 500)
    await game.reach(3)
    assert "react to a number" in (await game.overview())["problems"][0]
    await game.say(game.b, 9)
    assert game.count == 0
    assert (await game.call("POST", "/set", {"next": 4}))[1] == {"next": 4, "told": False}
    assert (await game.call("POST", "/rules"))[0] == 502


async def test_settings_out_of_range(game):
    await game.set(mistake="nonsense", chances=-5, milestone=-1, pause=10**9)
    config = await game.service.config()
    assert (config["mistake"], config["chances"], config["milestone"], config["pause"]) == ("reset", 0, 0, 10080)
    await game.reach(2)


# ------------------------------------------------------- commands and the page

async def test_overview_and_undo(game):
    await game.reach(12)
    await game.say(game.a, 99)
    body = await game.overview()
    assert (body["next"], body["record"], body["last"], body["counted"]) == (1, 12, None, 12)
    assert body["players"][0] == {"rank": 1, "name": "Bo", "counted": 6, "mistakes": 0, "highest": 12}
    (mistake,) = body["mistakes"]
    assert isinstance(mistake["id"], str) and mistake["undo"]
    assert (mistake["name"], mistake["wrote"], mistake["expected"], mistake["next"]) == ("Ann_a", 99, 13, 1)
    assert await game.call("POST", "/set", {"next": 13}) == (200, {"next": 13, "told": True})
    assert game.said[-1] == "✏️ The next number is now **13**."
    assert not (await game.overview())["mistakes"][0]["undo"]
    assert (await game.say(game.a, 13)).reactions == ["🏆"]

    game.guild.members.remove(game.a)
    body = await game.overview()
    assert body["mistakes"][0]["name"] == "Former member" and body["total_players"] == 1
    assert (await game.call("POST", "/forget"))[0] == 200
    body = await game.overview()
    assert (body["players"], body["mistakes"], body["next"], body["record"]) == ([], [], 14, 13)


async def test_only_the_newest_mistakes_are_kept(game):
    await game.set(mistake="keep")
    await game.reach(1)
    for _ in range(55):
        await game.say(game.b, 77)
    assert len(await game.service.store.mistakes()) == 50
    assert len((await game.overview())["mistakes"]) == 10


async def test_bad_requests(game):
    for bad in (True, "5", 0, -1, 1.5, 10**9 + 1, None):
        assert (await game.call("POST", "/set", {"next": bad}))[0] == 400
    assert (await game.call("POST", "/set", data=b"{"))[0] == 400
    assert (await game.call("POST", "/set", [1]))[0] == 400
    assert (await game.call("POST", "/set", data=b" " * 70_000))[0] == 413
    assert (await game.call("PUT", "/settings", {"values": {"chances": 11}}))[0] == 400
    status, body = await game.call("PUT", "/settings", {"values": {"chances": 3, "turns": "allow"}})
    assert status == 200 and {f["key"]: f["value"] for f in body["fields"]}["chances"] == 3


async def test_commands(game):
    assert "has not counted yet" in await game.command("counting stats", game.a)
    await game.reach(3)
    status = await game.command("counting status", game.a)
    assert "The next number is **4**" in status and "written by Ann\\_a" in status
    assert "Ann\\_a** is #1 with 2 counted and 0 wrong (100% right)" in await game.command("counting stats", game.a)
    assert "Manage Server" in await game.command("counting-admin set", game.a, 50)
    assert game.count == 3
    assert await game.command("counting-admin set", game.staff, 50) == "✅ The next number is **50**."
    assert await game.command("counting-admin rules", game.staff) == "✅ Posted in #counting."
    assert "Take turns" in game.said[-1].description
    assert len(await game.service.leaderboard()) == 2
    await game.command("counting top", game.a)


async def test_rules_follow_the_settings(game):
    await game.set(chances=1, mistake="ten", pause=1, sums=False, turns="mistake")
    rules = " ".join((await game.overview())["rules"])
    assert "1 mistake will be forgiven. After that, you go back to the last full ten." in rules
    assert "pauses for 1 minute." in rules and "Sums" not in rules
    await game.set(mistake="keep")
    assert "Nothing is lost" in " ".join((await game.overview())["rules"])


async def test_state_survives_reloads_and_untrusted_sources(game):
    await game.reach(4)
    for trusted in (False, True):
        assert await game.doppler.registry.unload("counting")
        assert game.bot.tree.get_commands() == []
        game.doppler.set_trusted(trusted)
        assert await game.doppler.registry.load("counting"), game.doppler.registry.errors
        await settle()
        assert game.count == 4
        (entry,) = await game.doppler.registry.describe()
        assert bool(entry["settings_schema"]) is not trusted
    await game.reach(5)


async def test_a_newer_database_is_refused_without_leftovers(game):
    await game.plugin.ctx.db.execute("PRAGMA user_version = 99")
    await game.doppler.registry.unload("counting")
    assert not await game.doppler.registry.load("counting")
    assert game.bot.tree.get_commands() == [] and game.bot.get_cog("CountingCog") is None
