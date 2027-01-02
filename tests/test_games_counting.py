"""Games: Counting, from the first number to the podium and the page."""

import asyncio
import sys
from datetime import timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT
from test_games import Interaction, buttons, games, text  # noqa: F401


class Message:
    type = discord.MessageType.default
    webhook_id = None

    def __init__(self, channel, author, content, message_id):
        self.channel, self.author, self.content, self.id = channel, author, content, message_id
        self.guild, self.reactions, self.deleted = channel.guild, [], False

    async def add_reaction(self, emoji):
        await asyncio.sleep(0)
        if self.channel.react_error:
            raise self.channel.react_error
        self.reactions.append(emoji)

    async def delete(self):
        self.deleted = True


class Channel(fakes.TextChannel):
    react_error = history_error = None

    def __init__(self, guild, name):
        super().__init__(guild, name)
        self.written, self.said, self.brief, self.shown = [], [], [], []

    async def send(self, content=None, *, view=None, file=None, allowed_mentions=None, delete_after=None):
        await asyncio.sleep(0)
        assert allowed_mentions.to_dict() == {"parse": []}
        if self.send_error:
            raise self.send_error
        if view:
            view.to_components()
            assert view.is_finished() and view.total_children_count <= 40
            self.shown.append((view, file.fp.getvalue()))
        else:
            self.said.append(content)
            self.brief.append(delete_after)

    async def history(self, *, limit, after, before, oldest_first):
        assert oldest_first
        await asyncio.sleep(0)
        if self.history_error:
            raise self.history_error
        found = [m for m in self.written if (not after or m.id > after.id) and (not before or m.id < before.id)]
        for message in found[:limit]:
            yield message


class Count:
    """A server with Counting turned on, and messages that are ten seconds apart."""

    def __init__(self, games):  # noqa: F811
        self.games, self.channel = games, Channel(games.guild, "counting")
        games.guild.channels.append(self.channel)
        self.clock = discord.utils.utcnow()

    counting = property(lambda self: self.games.service.counting)
    state = property(lambda self: self.counting.state)
    said = property(lambda self: self.channel.said)

    def write(self, author, content, after=10, channel=None):
        self.clock += timedelta(seconds=after)
        channel = channel or self.channel
        message_id = discord.utils.time_snowflake(self.clock) + fakes.next_id() % 999
        message = Message(channel, author, str(content), message_id)
        channel.written.append(message)
        channel.last_message_id = message.id
        return message

    async def event(self, name, *arguments):
        for listener in self.games.bot.extra_events[f"on_{name}"]:
            await listener(*arguments)

    async def say(self, author, content, after=10, channel=None):
        message = self.write(author, content, after, channel)
        await self.event("message", message)
        return message

    async def run(self, *authors):
        """Everybody writes the next right number, one after the other."""
        for author in authors:
            message = await self.say(author, self.state.count + 1)
        return message

    async def press(self, user, action):
        return await self.games.raw(user, f"games:counting:{action}", channel=self.channel)


@pytest.fixture
async def count(games):  # noqa: F811
    found = Count(games)
    for name in ("Ann", "Bo", "Cy", "Di"):
        setattr(found, name.lower(), await games.member(name))
    found.staff = await games.member("Sam", manage_guild=True)
    found.staff.guild_permissions.manage_messages = True
    await games.set(on_counting=True, counting_channel_id=found.channel.id, counting_every=10)
    await found.counting.look()
    (welcome,) = found.channel.shown
    assert "Counting starts here!" in text(welcome[0]) and "count up from 1" in text(welcome[0])
    found.channel.shown.clear()
    await games.set(counting_banners=False)
    return found


# ------------------------------------------------------------------------------------------- podium


async def test_the_podium(count):
    a, b, c, d = count.ann, count.bo, count.cy, count.di
    await count.run(a, b, a, c)
    await count.say(d, 9)                       # Wrong, so the count starts again. What was counted still stands.
    assert count.state.count == 0 and not count.channel.shown
    await count.run(a, b, c, a, b, a, d, b, a)
    assert not count.channel.shown
    last = await count.run(c)
    assert last.reactions == ["🏆"] and len(count.channel.shown) == 1
    view, picture = count.channel.shown[0]
    words = text(view)
    assert "**10!**" in words and "Who writes **11**?" in words and picture.startswith(b"\x89PNG")
    # Ann 2 + 4, Bo 1 + 3, Cy 1 + 2, Di 1: one line for each of the first three.
    assert [line for line in words.splitlines() if "right number" in line] == [
        f"🥇 {a.mention} · 6 right numbers · +**50** coins", f"🥈 {b.mention} · 4 right numbers · +**30** coins",
        f"🥉 {c.mention} · 3 right numbers · +**20** coins"]
    assert [await count.games.coins(who) for who in (a, b, c, d)] == [1050, 1030, 1020, 1000]
    counter = sys.modules[type(count.counting).__module__].Counter
    everybody = {one.user_id: one for one in await count.games.store.counters(counter)}
    assert all(one.new_counted == one.new_mistakes == 0 for one in everybody.values())
    assert (everybody[a.id].podiums, everybody[a.id].first_places, everybody[a.id].counted) == (1, 1, 6)
    assert everybody[d.id].podiums == 0 and everybody[b.id].first_places == 0

    # The next one starts from zero.
    await count.run(d, c, d, c, d, c, d, c, d, a)
    words = text(count.channel.shown[1][0])
    assert "**20!**" in words and f"🥇 {d.mention} · 5 right" in words and f"🥉 {a.mention} · 1 right number ·" in words
    assert b.mention not in words

    # It shows up in the results, as one round for everybody who took part.
    _, page = await count.games.call("GET", "/standings?sort=played&game=counting")
    assert {one["name"]: (one["played"], one["won"]) for one in page["members"]} == {
        "Ann": (2, 2), "Cy": (2, 2), "Di": (2, 1), "Bo": (1, 1)}


async def test_podium_ties(count):
    a, b, c = count.ann, count.bo, count.cy
    await count.games.set(counting_every=6, counting_mistake="keep", counting_coins=0)
    await count.say(a, 7)       # Counting from nothing: this is only a hint.
    await count.run(a, b, c, b)
    await count.say(b, 99)
    await count.run(a, c)
    words = text(count.channel.shown[0][0]).splitlines()
    # Two each. Bo made a mistake, and Ann was done before Cy.
    assert [who for line in words for who in ("Ann", "Bo", "Cy") if getattr(count, who[:3].lower().strip()).mention
            in line] == ["Ann", "Cy", "Bo"]
    assert "coins" not in "".join(words)


async def test_no_coins_for_one_alone_and_a_daily_limit(count):
    await count.games.set(counting_turns="allow", trivia_day=60, counting_every=3)
    await count.run(*[count.ann] * 3)
    assert await count.games.coins(count.ann) == 1000 and "1 member" not in text(count.channel.shown[0][0])
    for _ in range(2):
        await count.run(count.ann, count.ann, count.bo)
    assert await count.games.coins(count.ann) == 1060 and "+**10** coins" in text(count.channel.shown[-1][0])


async def test_profile_pictures(count, caplog):
    asked = []

    class Avatar:
        url = "https://cdn.example/a.png"

        def __init__(self, data):
            self.data = data

        def replace(self, **options):
            assert options == {"size": 128, "format": "png"}
            return self

        async def read(self):
            asked.append(self)
            if isinstance(self.data, Exception):
                raise self.data
            return self.data

    face = next((ROOT / "levels" / "assets" / "avatars").glob("*.png")).read_bytes()
    await count.games.set(counting_every=3, counting_turns="allow")
    count.ann.display_avatar = Avatar(face)
    await count.run(count.ann, count.bo, count.ann)
    with_face = count.channel.shown[0][1]
    await count.run(count.ann, count.bo, count.ann)
    assert len(asked) == 1      # Kept from the first time.
    broken = [Avatar(b"no picture"), Avatar(discord.DiscordException("gone")), Avatar(TimeoutError())]
    for number, avatar in enumerate(broken):
        avatar.url = f"https://cdn.example/{number}.png"
        count.ann.display_avatar = avatar
        await count.run(count.ann, count.bo, count.ann)
    assert len(count.channel.shown) == 5 and with_face != count.channel.shown[-1][1]
    assert "cdn.example" not in caplog.text


async def test_somebody_left_before_the_podium(count):
    await count.games.set(counting_every=3)
    await count.run(count.ann, count.bo)
    count.games.guild.members.remove(count.ann)
    await count.run(count.cy)
    assert "Former member" in text(count.channel.shown[0][0])


async def test_podium_off(count):
    await count.games.set(counting_every=0)
    await count.run(*[count.ann, count.bo] * 15)
    assert count.state.count == 30 and not count.channel.shown
    assert "podium" not in "".join(await count.counting.rules(await count.games.service.config()))


# ------------------------------------------------------------------------------------------ banners


async def test_a_banner_when_the_count_restarts(count):
    await count.games.set(counting_banners=True, counting_every=0)
    await count.run(count.ann, count.bo, count.ann)
    await count.say(count.cy, 9)
    ((view, picture),) = count.channel.shown
    assert "made it to **3**, a new record!" in text(view) and "The next number is **1**" in text(view)
    assert picture.startswith(b"\x89PNG") and "see-now" in buttons(view) and not count.said
    await count.games.set(counting_mistake="ten")
    await count.run(*[count.ann, count.bo] * 6)
    await count.say(count.cy, 50)       # Back to 10 is no restart.
    assert len(count.channel.shown) == 1 and "**11**" in count.said[-1]
    await count.counting.set_next(1)
    assert "starts again" in text(count.channel.shown[-1][0]) and len(count.channel.shown) == 2
    await count.counting.set_next(5)
    assert len(count.channel.shown) == 2 and "**5**" in count.said[-1]


async def test_a_banner_when_it_is_new(count):
    await count.games.set(counting_banners=True)
    await count.run(count.ann)
    for _ in range(2):
        await count.games.service.tick()
    assert not count.channel.shown      # It was there already.
    registry = count.games.doppler.registry
    await registry.unload("games")
    await registry.load("games")
    await fakes.settle(registry)
    await count.games.service.tick()
    assert not count.channel.shown      # Restarting the bot is no news.
    await count.games.set(on_counting=False)
    await count.games.service.tick()
    count.write(count.bo, 2)
    await count.games.set(on_counting=True)
    await asyncio.gather(count.games.service.tick(), count.counting.look())
    ((view, _),) = count.channel.shown
    assert "goes on here" in text(view) and "The next number is **2**" in text(view)
    moved = Channel(count.games.guild, "numbers")
    count.games.guild.channels.append(moved)
    await count.games.set(counting_channel_id=moved.id)
    await count.say(count.bo, 2, channel=moved)         # Faster than the bot's look around.
    assert len(moved.shown) == 1 and "**3**" in text(moved.shown[0][0]) and count.state.count == 2


# ------------------------------------------------------------------------------------------ playing


async def test_turns_and_sums(count):
    a, b = count.ann, count.bo
    await count.run(a)
    again = await count.say(a, 2)
    assert again.reactions == ["⏳"] and "somebody else" in count.said[-1] and count.state.count == 1
    assert len(count.said) == 1 and (await count.say(a, 2)) and len(count.said) == 1      # Said only once.
    assert (await count.say(b, "1+1")).reactions == ["✅"]
    assert (await count.say(a, "2*9")).reactions == ["❓"] and count.state.count == 2
    assert (await count.say(a, "hello 3")).reactions == []
    await count.games.set(counting_turns="allow")
    await count.run(b, b)
    await count.games.set(counting_turns="mistake")
    assert (await count.say(b, 5)).reactions == ["❌"] and count.state.count == 0
    assert "two numbers in a row" in count.said[-1]


@pytest.mark.parametrize(("what", "back"), [("reset", 0), ("ten", 10), ("hundred", 0), ("keep", 13)])
async def test_a_wrong_number(count, what, back):
    await count.games.set(counting_mistake=what, counting_every=0)
    await count.run(*[count.ann, count.bo] * 6, count.ann)
    wrong = await count.say(count.bo, 15)
    assert wrong.reactions == ["❌"] and count.state.count == back
    assert f"The next number is **{back + 1}**" in count.said[-1]
    assert (await count.say(count.cy, 14, after=1)).reactions == (["⏱️"] if what != "keep" else ["✅"])


async def test_second_chances_and_a_pause(count):
    await count.games.set(counting_chances=1, counting_pause=5)
    await count.run(count.ann, count.bo)
    await count.say(count.cy, 9)
    assert count.state.count == 2 and "last second chance" in count.said[-1]
    assert (await count.say(count.cy, 3)).reactions == ["⏳"] and "pauses for another 5 minutes" in count.said[-1]
    await count.say(count.di, 9)
    assert count.state.count == 0
    assert (await count.say(count.cy, 1, after=300)).reactions == ["✅"]


async def test_two_at_once(count):
    await count.run(count.ann)
    first, second = count.write(count.bo, 2), count.write(count.cy, 2, after=1)
    await asyncio.gather(count.event("message", first), count.event("message", second))
    assert first.reactions == ["✅"] and second.reactions == ["⏱️"] and count.state.count == 2


async def test_tidy(count):
    await count.games.set(counting_tidy=True)
    chat, staff = await count.say(count.ann, "hi"), await count.say(count.staff, "hi")
    assert chat.deleted and not staff.deleted
    right = await count.run(count.ann)
    again = await count.say(count.ann, 2)
    assert again.deleted and not right.deleted and count.channel.brief[-1] == 10


async def test_other_channels_and_bots(count):
    other = Channel(count.games.guild, "chat")
    assert not (await count.say(count.ann, 1, channel=other)).reactions
    robot = await count.games.member("Robot")
    robot.bot = True
    await count.say(robot, 1)
    await count.games.set(on_counting=False)
    await count.say(count.ann, 1)
    assert count.state.count == 0


async def test_deleted_and_edited(count):
    message = await count.run(count.ann)
    edit = SimpleNamespace(message_id=message.id, data={"content": "1"})
    await count.event("raw_message_edit", edit)
    await count.event("raw_message_edit", SimpleNamespace(message_id=message.id, data={"embeds": []}))
    assert not count.said
    edit.data["content"] = "5"
    await count.event("raw_message_edit", edit)
    await count.event("raw_message_delete", SimpleNamespace(message_id=message.id))
    assert len(count.said) == 1 and "was edited" in count.said[0]
    message = await count.run(count.bo)
    await count.event("raw_bulk_message_delete", SimpleNamespace(message_ids={message.id}))
    assert "was deleted" in count.said[-1] and "**3**" in count.said[-1]


async def test_after_a_restart(count):
    await count.run(*[count.ann, count.bo] * 4)
    registry = count.games.doppler.registry
    await registry.unload("games")
    for number, who in ((9, count.ann), (10, count.bo), (11, count.ann), (20, count.cy)):
        count.write(who, number)
    assert await registry.load("games"), registry.errors
    await fakes.settle(registry)
    assert count.state.count == 11 and "The next number is **12**" in count.said[-1]
    assert "**10!**" in text(count.channel.shown[0][0])      # The podium was not forgotten.
    await fakes.settle(registry)
    assert (await count.say(count.bo, 21)).reactions == ["❓"] and count.state.count == 11
    # And after the connection was lost.
    await count.event("disconnect")
    count.write(count.bo, 12)
    await count.event("ready")
    assert count.state.count == 12
    await count.event("disconnect")
    count.write(count.ann, 13)
    await count.say(count.bo, 14)
    assert count.state.count == 14


async def test_discord_refuses(count):
    answer = SimpleNamespace(status=403, reason="no")
    count.channel.react_error = discord.Forbidden(answer, "no")
    await count.run(count.ann)
    assert any("react to a number" in problem for problem in (await count.counting.overview())["problems"])
    count.channel.react_error, count.channel.send_error = None, discord.Forbidden(answer, "no")
    await count.games.set(counting_every=3)
    await count.run(count.bo, count.ann, count.bo, count.ann, count.bo)
    assert count.state.count == 6
    status, body = await count.games.call("POST", "/counting/rules", {})
    assert status == 502 and "#counting" in str(body)


# ------------------------------------------------------------------------------------ buttons, page


async def test_commands_and_buttons(count):
    g = count.games
    await count.run(count.ann, count.bo, count.ann)
    opened = await g.command(count.ann, play="counting")
    assert opened.private and "The next number is **4**" in text(opened.shown) and opened.file
    assert "next" not in buttons(opened.shown)
    assert "without a bet" in (await g.command(count.ann, play="counting", bet="5")).last
    top = await count.press(count.ann, "top")
    assert "🥇 Ann · **2** right" in text(top.shown) and top.private is None        # The same message changed.
    mine = await count.press(count.ann, "see-mine")
    assert mine.private and "You are **#1**" in text(mine.shown) and "100% were right" in text(mine.shown)
    assert "not counted yet" in text((await count.press(count.di, "see-mine")).shown)
    assert "Manage Server" in (await count.press(count.ann, "next")).last
    assert "no longer" in (await count.press(count.staff, "nonsense")).last
    shown = await g.command(count.staff, play="counting")
    assert "next" in buttons(shown.shown)
    form = (await count.press(count.staff, "next")).modal
    for words, number in (("no", 4), ("0", 4), ("1,500", 1500)):
        form.field._value = words
        await form.on_submit(Interaction(count.staff, count.channel))
        assert count.state.count + 1 == number
    await count.press(count.staff, "rules")
    assert "count up from 1" in text(count.channel.shown[-1][0])
    lobby = await g.command(count.ann, name="games")
    # It has a channel of its own, so there is no button. One in an old lobby still works.
    assert "go-counting" not in buttons(lobby.shown)
    assert f"**Counting** goes on in {count.channel.mention}" in text(lobby.shown)
    assert "The next number" in text((await g.raw(count.ann, "games:lobby:go-counting")).shown)
    await g.set(on_counting=False)
    assert (await g.command(count.ann, play="counting")).shown is None


async def test_the_page(count):
    g = count.games
    await count.run(*[count.ann, count.bo] * 6)
    await count.say(count.cy, 50)
    status, page = await g.call("GET", "/counting")
    assert status == 200 and page["next"] == 1 and page["record"] == 12 and page["channel"] == "counting"
    assert page["podium"]["number"] == 10 and [one["counted"] for one in page["podium"]["places"]] == [5, 5]
    assert page["mistakes"][0]["undo"] and page["mistakes"][0]["expected"] == 13
    status, page = await g.call("POST", "/counting/next", {"next": 13})
    assert page["next"] == 13 and page["told"] and not page["mistakes"][0]["undo"]
    for wrong in (0, "5", True, None, 10 ** 12):
        assert (await g.call("POST", "/counting/next", {"next": wrong}))[0] == 400
    assert (await g.call("POST", "/counting/rules", {}))[1] == {"channel": "counting"}
    await g.call("POST", "/forget", {"member": str(count.ann.id)})
    _, page = await g.call("GET", "/counting")
    assert "Ann" not in [one["name"] for one in page["best"]] and page["podium"] is None
    status, page = await g.call("POST", "/counting/forget", {})
    assert status == 200 and not page["best"] and not page["mistakes"] and page["record"] == 12 and page["next"] == 13


async def test_what_is_missing(count):
    async def problems():
        return (await count.games.call("GET", "/overview"))[1]["problems"][1:]     # The first one is about Economy.

    assert not await problems()
    await count.games.set(counting_channel_id=0)
    assert "Choose the channel for Counting" in (await problems())[0]
    assert (await count.games.call("POST", "/counting/next", {"next": 5}))[0] == 400
    await count.games.set(counting_channel_id=5)
    assert "no longer exists" in (await problems())[0]
    await count.games.set(counting_channel_id=count.channel.id)
    count.channel.deny(count.games.guild.me, "attach_files")
    assert "Attach Files in #counting" in (await problems())[0]


async def test_next_to_the_separate_plugin(count):
    """Counting Game is gone from this repository, but servers can still have it."""
    registry, channel = count.games.doppler.registry, count.channel
    assert (await count.games.call("POST", "/counting/take-over", {}))[0] == 400     # It is not there.
    settings = {"channel_id": 0, "mistake": "ten", "chances": 2, "turns": "ignore", "pause": 0, "sums": True,
                "reactions": True, "guard": True, "tidy": False}

    async def config():
        return dict(settings)

    async def players():
        return [SimpleNamespace(user_id=member.id, counted=6, mistakes=1, highest=highest, mistake_id=0)
                for member, highest in ((count.ann, 11), (count.bo, 12))]

    state = SimpleNamespace(count=12, user_id=count.bo.id, message_id=5, seen_id=5, used=1, record=12, record_id=5,
                            old_record=0)
    service = SimpleNamespace(state=state, config=config, store=SimpleNamespace(players=players))
    registry.loaded["counting"] = SimpleNamespace(instance=SimpleNamespace(service=service))
    try:
        assert (await count.games.call("POST", "/counting/take-over", {}))[0] == 400     # It has no channel yet.
        settings["channel_id"] = channel.id
        await count.say(count.ann, 1)
        assert count.state.count == 0       # Only one of them counts.
        assert "separate Counting Game" in (await count.counting.overview())["problems"][0]
        status, body = await count.games.call("POST", "/counting/take-over", {})
        assert status == 200 and body == {"next": 13, "members": 2}
        await count.say(count.ann, 13)
        assert count.state.count == 12
    finally:
        del registry.loaded["counting"]
    # What was written before the other one left counts as well.
    assert (await count.say(count.bo, 14)).reactions == ["✅"] and count.state.count == 14
    page = await count.counting.overview()
    assert page["counted"] == 14 and not page["other"] and not page["problems"] and page["record"] == 14
    assert "last full ten" in "".join(page["rules"])
    assert (await count.games.call("POST", "/counting/take-over", {}))[0] == 400
