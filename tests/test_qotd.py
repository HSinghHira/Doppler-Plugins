import asyncio
import importlib
import time
from datetime import UTC, date, datetime
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

from dopplerbot.plugins import endpoints

HOUR, DAY = 3600, 86400
NOW = datetime(2027, 1, 4, 10, 0, tzinfo=UTC).timestamp()       # A Monday.


class Member(fakes.Member):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.inbox = []
        self.guild.members.append(self)

    async def send(self, content, *, allowed_mentions):
        self.inbox.append(content)

    async def remove_roles(self, role, *, reason):
        self.roles.remove(role)


class Message(fakes.Message):
    pinned = False

    async def create_thread(self, *, name, slowmode_delay):
        if self.channel.thread_error:
            raise self.channel.thread_error
        thread = Thread(self.channel, name, discord.ChannelType.public_thread, True)
        thread.id, thread.slow = self.id, slowmode_delay
        self.channel.guild.all_threads[thread.id] = thread
        return thread


class Thread(fakes.Thread):
    pinned = False
    thread_error = None

    async def edit(self, *, pinned=None, **options):
        self.pinned = self.pinned if pinned is None else pinned
        if options:
            await super().edit(**options)

    async def send(self, content=None, *, poll=None, **options):
        return await send(self, content, poll, options)

    async def history(self, *, limit, after, oldest_first):
        assert oldest_first
        for message in [one for one in self.messages if one.id > after.id][:limit]:
            yield message


async def send(channel, content, poll, options):
    await asyncio.sleep(0)
    if channel.send_error or poll and channel.poll_error:
        raise channel.send_error or channel.poll_error
    message = Message(channel, content, options.get("embed"), options.get("view"), options.get("allowed_mentions"))
    assert message.view is None or message.view.is_finished(), "discord.py must not listen as well"
    message.poll = poll
    channel.messages.append(message)
    return message


class Channel(fakes.TextChannel):
    thread_error = poll_error = None

    async def send(self, content=None, *, poll=None, **options):
        return await send(self, content, poll, options)

    history = Thread.history

    def get_partial_message(self, message_id):
        partial, channel = super().get_partial_message(message_id), self

        async def unpin():
            partial._find().pinned = False

        async def edit(*, embed, view):
            message = partial._find()
            message.embed, message.view = embed, view
            message.buttons = fakes._labels(view)
        partial.unpin, partial.edit = unpin, edit
        assert channel is partial.channel
        return partial


Thread.poll_error = None


class Forum(discord.ForumChannel):
    category, slow = None, 0
    permissions_for, deny = fakes.TextChannel.permissions_for, fakes.TextChannel.deny
    _flags = 0

    def __init__(self, guild, name):
        self.guild, self.id, self.name, self.denied = guild, fakes.next_id(), name, {}
        self._available_tags, self.made, self.category_id = {}, [], None
        guild.channels.append(self)

    available_tags = property(lambda self: list(self._available_tags.values()))

    async def create_thread(self, *, name, slowmode_delay, applied_tags, **options):
        thread = Thread(self, name, discord.ChannelType.public_thread, True)
        thread.tags = [tag.name for tag in applied_tags]
        message = await thread.send(**options)
        message.id = thread.id
        self.guild.all_threads[thread.id] = thread
        self.made.append(thread)
        return SimpleNamespace(thread=thread, message=message)


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http = doppler, http
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        self.channel, self.staff_room = Channel(self.guild, "questions"), Channel(self.guild, "staff")
        self.guild.channels += [self.channel, self.staff_room]
        self.staff_role = self.guild.role("Staff")
        self.robin, self.kim = Member(self.guild, "Robin"), Member(self.guild, "Kim")
        self.alex = Member(self.guild, "Alex", roles=[self.staff_role])
        self.admin = Member(self.guild, "Sam", manage_guild=True)
        self.guild.me.roles = [self.guild.role("Doppler", position=9)]
        self.guild.me.guild_permissions = discord.Permissions.all()
        self.guild.me.bot = True

    plugin = property(lambda self: self.registry.loaded["qotd"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    async def load(self):
        """Without the clock. Tests call tick() themselves."""
        assert await self.registry.load("qotd"), self.registry.errors
        for task in list(self.service._tasks):
            task.cancel()
        await asyncio.gather(*self.service._tasks, return_exceptions=True)
        return self

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/qotd{path}", **options) as response:
            return response.status, await response.json()

    async def command(self, name, user, **arguments):
        cog = self.bot.get_cog("QotdCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user, self.channel)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction

    async def event(self, name, payload):
        for listener in self.bot.extra_events[f"on_{name}"]:
            await listener(payload)

    async def press(self, action, user, number=0):
        interaction = fakes.Interaction(user, self.channel)
        interaction.type = discord.InteractionType.component
        interaction.data = {"custom_id": f"qotd:{action}:{number}"}
        await self.event("interaction", interaction)
        return interaction

    async def send(self, form, user, **values):
        form.to_dict()      # What Discord would get.
        for name, value in values.items():
            getattr(form, name)._value = value
        interaction = fakes.Interaction(user, self.channel)
        try:
            await form.on_submit(interaction)
        except Exception as error:
            await form.on_error(interaction, error)
        return interaction

    async def suggest(self, user=None, question="What is your favourite colour?", answers=""):
        opened = await self.command("qotd suggest", user or self.robin)
        assert opened.modal, opened.last
        return await self.send(opened.modal, user or self.robin, question=question, answers=answers)

    def place(self):
        return self.guild.all_threads.get(self.service.post["place"]) or self.channel

    async def say(self, user, text="My answer", place=None, kind=discord.MessageType.default):
        message = Message(place or self.place(), text)
        message.author, message.type = user, kind
        message.channel.messages.append(message)
        await self.event("message", message)
        return message

    async def ask(self):
        done = await self.service.ask()
        await asyncio.gather(*self.service._tasks)
        return done

    async def waiting(self):
        return (await self.store.page("waiting", "", "", "order", 0, 1))[0]


@pytest.fixture
async def qotd(doppler, http):
    doppler.install(ROOT / "qotd")
    harness = await Harness(doppler, http).load()
    await harness.set(channel_id=harness.channel.id, staff_role_id=harness.staff_role.id,
                      staff_channel_id=harness.staff_room.id, order="order", low=0, times="12:00")
    await harness.service.add_many("First question?\nSecond question?\nTea or coffee? | Tea | Coffee\nFourth question?")
    return harness


def modules(qotd, name):
    return importlib.import_module(f"{type(qotd.service).__module__.rpartition('.')[0]}.{name}")


# ------------------------------------------------------------------- schedule

async def test_times(qotd):
    schedule = modules(qotd, "schedule")
    berlin = schedule.read_zone("Europe/Berlin")

    def first(count, after="2027-01-04 10:00", where=UTC, **plan):
        plan = schedule.Plan(**{"times": ((12, 0),), **plan})
        now = datetime.fromisoformat(after).replace(tzinfo=where).timestamp()
        plan, found = schedule.begin(plan, where, now), []
        for _ in range(count):
            now = schedule.following(plan, where, now)
            found.append(datetime.fromtimestamp(now, where).strftime("%d %H:%M"))
        return found

    week = tuple(range(7))
    assert first(3, weekdays=week) == ["04 12:00", "05 12:00", "06 12:00"]
    assert first(4, weekdays=week, times=((9, 0), (18, 30))) == ["04 18:30", "05 09:00", "05 18:30", "06 09:00"]
    assert first(3, weekdays=(0, 2)) == ["04 12:00", "06 12:00", "11 12:00"]
    assert first(3, weekdays=(0, 2), every=2) == ["04 12:00", "06 12:00", "18 12:00"]
    assert first(3, after="2027-01-07 13:00", weekdays=(0,), every=2) == ["11 12:00", "25 12:00", "08 12:00"]
    assert first(3, days=True, every=3) == ["04 12:00", "07 12:00", "10 12:00"]
    assert first(2, after="2027-01-04 13:00", days=True, every=30) == ["05 12:00", "04 12:00"]
    # The clocks change in the night to 28 March, when 2:30 does not exist.
    assert first(3, after="2027-03-27 13:00", where=berlin, weekdays=week) == ["28 12:00", "29 12:00", "30 12:00"]
    assert first(2, after="2027-03-27 13:00", where=berlin, weekdays=week, times=((2, 30),)) == [
        "28 03:30", "29 02:30"]
    assert schedule.describe(schedule.Plan(((9, 0), (18, 0)), (0, 4), every=2)) == \
        "Every 2 weeks on Monday and Friday at 09:00 and 18:00"
    assert schedule.describe(schedule.Plan(((9, 0),), tuple(range(7)), start=date(2027, 1, 1))) == \
        "Every day at 09:00"


@pytest.mark.parametrize("values", [
    {"times": ""}, {"times": "25:00"}, {"times": "noon"}, {"times": "1:00 2:00 3:00 4:00"}, {"weekdays": ""},
    {"weekdays": "Mon, Someday"}, {"timezone": "Nowhere/Land"}, {"milestones": "1"}, {"milestones": "1 2 3 4"},
    {"milestones": "²"}, {"milestones": "x"}, {"every": 0}, {"channel_id": "12"}, {"order": "odd"},
])
async def test_settings_that_make_no_sense_are_refused(qotd, values):
    status, body = await qotd.call("PUT", "/settings", {"values": values})
    assert status == 400 and body["message"]
    for key, value in values.items():       # Doppler's own form does not check.
        if isinstance(value, str) and key != "channel_id":
            await qotd.set(**{key: value})
    await asyncio.gather(qotd.service.quietly(qotd.service.tick()))
    assert (await qotd.call("GET", "/overview"))[0] == 200


async def test_asks_on_time_once_and_goes_on(qotd):
    await qotd.service.tick(NOW)
    assert qotd.channel.messages == []
    for late in (2 * HOUR + 5, 2 * HOUR + 30, 3 * HOUR):
        await qotd.service.tick(NOW + late)
    (message,) = qotd.channel.messages
    assert "First question?" in message.embed.description and "#1" in message.embed.footer.text
    assert message.buttons == ["My streak", "Suggest a question"]
    assert qotd.guild.all_threads[message.id].name == "#1: First question?"
    await qotd.service.tick(NOW + DAY + 2 * HOUR)
    assert "Second question?" in qotd.channel.messages[1].embed.description


async def test_survives_a_restart_and_leaves_out_what_is_too_late(qotd):
    await qotd.service.tick(NOW)
    await qotd.registry.unload("qotd")
    await qotd.load()
    await qotd.service.tick(NOW + 2 * HOUR + 59 * 60)
    assert len(qotd.channel.messages) == 1, "less than an hour late"
    await qotd.service.tick(NOW + 5 * DAY)
    assert len(qotd.channel.messages) == 1, "five missed ones do not come at once"
    assert "left out" in qotd.staff_room.messages[-1].embed.description
    await qotd.service.tick(NOW + 5 * DAY + 2 * HOUR)
    assert len(qotd.channel.messages) == 2
    assert await qotd.store.recall("problem") == ""


async def test_tries_again_when_discord_fails(qotd):
    await qotd.service.tick(NOW)
    due = NOW + 2 * HOUR
    qotd.channel.send_error = fakes.http_error(discord.HTTPException, 500)
    for wait in (0, 60, 400, 800):
        await qotd.service.tick(due + wait)
    assert len(qotd.staff_room.messages) == 1, "staff are told once"
    qotd.channel.send_error = None
    await qotd.service.tick(due + 820)
    assert qotd.channel.messages == [], "not before five minutes have passed"
    await qotd.service.tick(due + 1200)
    await qotd.service.tick(due + 1300)
    assert len(qotd.channel.messages) == 1 and "First" in qotd.channel.messages[0].embed.description
    assert (await qotd.service.overview())["posts"][0]["number"] == 1


async def test_what_goes_wrong_after_posting_does_not_ask_twice(qotd, monkeypatch):
    await qotd.service.tick(NOW)
    monkeypatch.setattr(qotd.service, "_tidy", lambda *_: 1 / 0)
    await qotd.service.tick(NOW + 2 * HOUR)
    await qotd.service.tick(NOW + 2 * HOUR + 600)
    assert len(qotd.channel.messages) == 1
    assert any("not everything" in notice for notice in await qotd.service.notices())


async def test_a_changed_schedule_counts_from_now(qotd):
    await qotd.service.tick(NOW)
    await qotd.set(times="11:00", timezone="Europe/Berlin", repeat="days", every=3)
    await qotd.service.tick(NOW + 60)       # 11:01 in Berlin.
    clock = await qotd.store.recall("clock")
    assert datetime.fromtimestamp(clock["next_at"], UTC).strftime("%d %H:%M") == "05 10:00"


async def test_pause(qotd):
    await qotd.service.tick(NOW)
    await qotd.store.remember("pause", {"until": NOW + DAY})
    await qotd.service.tick(NOW + 2 * HOUR)
    assert qotd.channel.messages == []
    await qotd.service.tick(NOW + DAY + 1)
    assert await qotd.store.recall("pause") is None
    await qotd.service.tick(NOW + DAY + 2 * HOUR)
    assert len(qotd.channel.messages) == 1
    assert "Paused for 2 days" in (await qotd.command("qotd-admin pause", qotd.admin, days=2)).last
    assert "Paused until <t:" in (await qotd.command("qotd-admin queue", qotd.admin)).last
    assert (await qotd.service.when())["until"] > time.time()
    assert "next question comes" in (await qotd.command("qotd-admin resume", qotd.admin)).last
    assert "not paused" in (await qotd.command("qotd-admin resume", qotd.admin)).last
    for days in (-1, 366, True, "1", None):
        assert (await qotd.call("POST", "/pause", {"days": days}))[0] == 400


# --------------------------------------------------------------------- asking

async def test_notifies_only_the_role(qotd):
    role = qotd.guild.role("Curious")
    await qotd.set(ping_role_id=role.id)
    await qotd.ask()
    message = qotd.channel.messages[0]
    assert message.content == role.mention
    assert message.allowed_mentions.roles == [role] and message.allowed_mentions.everyone is False
    await qotd.set(ping_role_id=qotd.guild.id)
    await qotd.ask()
    assert qotd.channel.messages[1].content is None, "never everybody"


async def test_poll_pin_and_closing_the_thread_before(qotd):
    await qotd.set(pin=True, lock_old=True, slowmode="60")
    for _ in range(3):
        await qotd.ask()
    questions = [message for message in qotd.channel.messages if message.embed]
    assert [message.pinned for message in questions] == [False, False, True]
    threads = [qotd.guild.all_threads[message.id] for message in questions]
    assert [thread.locked for thread in threads] == [True, True, False] and threads[0].slow == 60
    (poll,) = [message.poll for message in qotd.channel.messages if message.poll]
    assert [answer.text for answer in poll.answers] == ["Tea", "Coffee"]
    assert 1 <= poll.duration.total_seconds() / HOUR <= 25


async def test_says_what_did_not_work(qotd):
    qotd.channel.thread_error = qotd.channel.poll_error = fakes.forbidden()
    await qotd.service.put_first((await qotd.store.same("Tea or coffee?"))["id"])
    done = await qotd.ask()
    assert "Create Public Threads" in done["problem"] and "Create Polls" in done["problem"]
    await qotd.say(qotd.robin, place=qotd.channel)
    assert (await qotd.service.standing(qotd.robin))["answers"] == 1, "then the channel counts"
    qotd.channel.deny(qotd.guild.me, "embed_links")
    assert "Embed Links" in (await qotd.command("qotd-admin post", qotd.admin)).last


async def test_forum(qotd):
    forum = Forum(qotd.guild, "daily")
    games = discord.ForumTag(name="Games")
    forum._available_tags = {1: discord.ForumTag(name="Other"), 2: games}
    saved = await qotd.call("PUT", "/settings", {"values": {"channel_id": str(forum.id)}})
    assert saved[0] == 200
    await qotd.set(pin=True)
    await qotd.service.add("Which game?", "games", first=True)
    done = await qotd.ask()
    assert forum.made[0].tags == ["Games"] and forum.made[0].name == "#1: Which game?" and forum.made[0].pinned
    assert done["url"].endswith(f"/{forum.made[0].id}/{forum.made[0].id}")
    forum._flags = discord.ChannelFlags(require_tag=True).value
    await qotd.ask()
    assert forum.made[1].tags == ["Other"] and not forum.made[0].pinned
    await qotd.say(qotd.robin, place=forum.made[1])
    assert (await qotd.service.standing(qotd.robin))["answers"] == 1
    await qotd.set(staff_channel_id=forum.id)
    assert any("channel for staff" in notice for notice in await qotd.service.notices())


async def test_rounds(qotd):
    await qotd.set(order="shuffle", low=2)
    seen = [(await qotd.ask())["text"] for _ in range(4)]
    assert len(set(seen)) == 4
    warnings = [message.embed.description for message in qotd.staff_room.messages]
    assert warnings[0].startswith("Only 2 questions are left") and warnings[1].startswith("That was the last")
    assert (await qotd.ask())["text"] != seen[-1], "not the same one twice in a row"
    await qotd.set(at_end="stop")
    for _ in range(3):
        await qotd.ask()
    assert "no question left" in (await qotd.command("qotd-admin post", qotd.admin)).last
    assert any("All questions were asked" in notice for notice in await qotd.service.notices())
    assert (await qotd.call("POST", "/again", {}))[0] == 200
    assert (await qotd.call("POST", "/skip", {}))[0] == 200
    assert (await qotd.store.counts())["upcoming"] == 3


async def test_two_at_once_do_not_ask_the_same(qotd):
    await asyncio.gather(qotd.service.ask(), qotd.service.ask())
    texts = [message.embed.description for message in qotd.channel.messages]
    assert len(texts) == 2 and "First" in texts[0] and "Second" in texts[1]


# -------------------------------------------------------------------- answers

async def test_streaks_milestones_and_roles(qotd):
    role = qotd.guild.role("Regular")
    await qotd.set(milestones="2, 3", role_1_id=role.id, take_roles=True)
    await qotd.ask()
    await qotd.say(qotd.robin)
    await qotd.say(qotd.robin)
    await qotd.say(qotd.kim)
    standing = await qotd.service.standing(qotd.robin)
    assert (standing["answers"], standing["streak"]) == (1, 1), "only the first message counts"
    await qotd.ask()
    await qotd.say(qotd.robin)
    assert role in qotd.robin.roles and "2 questions in a row" in qotd.place().messages[-1].content
    await qotd.ask()
    assert (await qotd.service.standing(qotd.kim))["streak"] == 0, "Kim has missed one"
    await qotd.say(qotd.kim)
    assert (await qotd.service.standing(qotd.kim))["streak"] == 1
    assert role in qotd.robin.roles, "there is still time to answer"
    await qotd.ask()
    assert role not in qotd.robin.roles
    standing = await qotd.service.standing(qotd.robin)
    assert (standing["streak"], standing["best"], standing["answers"]) == (0, 2, 2)
    await qotd.say(qotd.robin)
    assert (await qotd.service.standing(qotd.robin))["streak"] == 1


async def test_what_does_not_count(qotd):
    await qotd.say(qotd.robin, place=qotd.channel)
    await qotd.ask()
    old = qotd.place()
    bot = Member(qotd.guild, "Other bot")
    bot.bot = True
    await qotd.say(bot)
    await qotd.say(qotd.robin, place=qotd.channel)
    await qotd.say(qotd.robin, kind=discord.MessageType.pins_add)
    await qotd.ask()
    await qotd.say(qotd.robin, place=old)
    assert await qotd.service.top("answers", 10) == []
    await qotd.set(streaks=False)
    await qotd.say(qotd.robin)
    assert await qotd.service.top("answers", 10) == []


async def test_votes_count(qotd):
    await qotd.service.put_first((await qotd.store.same("Tea or coffee?"))["id"])
    await qotd.ask()
    poll = qotd.channel.messages[-1]
    for message_id in (1, poll.id, poll.id):
        await qotd.event("raw_poll_vote_add", SimpleNamespace(message_id=message_id, user_id=qotd.kim.id))
    assert (await qotd.service.standing(qotd.kim))["answers"] == 1


async def test_answers_while_the_bot_was_away(qotd):
    await qotd.ask()
    await qotd.say(qotd.kim)
    await qotd.registry.unload("qotd")
    for user in (qotd.robin, qotd.kim, qotd.guild.me):
        message = Message(next(iter(qotd.guild.all_threads.values())), "Hi")
        message.author, message.type = user, discord.MessageType.default
        message.channel.messages.append(message)
    await qotd.load()
    await qotd.service.catch_up()
    assert [(one["name"], one["answers"]) for one in await qotd.service.top("answers", 9)] in (
        [("Kim", 1), ("Robin", 1)], [("Robin", 1), ("Kim", 1)])


async def test_a_role_with_powers_is_never_given(qotd):
    role = qotd.guild.role("Mods", permissions=discord.Permissions(ban_members=True).value)
    await qotd.set(milestones="2", role_1_id=role.id)
    for _ in range(2):
        await qotd.ask()
        await qotd.say(qotd.robin)
    assert role not in qotd.robin.roles
    assert any("staff permissions: Ban Members" in notice for notice in await qotd.service.notices())


async def test_leaderboard(qotd):
    assert "Nobody has a streak" in (await qotd.command("qotd top", qotd.robin)).last
    assert "Nobody has answered" in (await qotd.command("qotd top", qotd.robin, by="answers")).last
    for _ in range(2):
        await qotd.ask()
        await qotd.say(qotd.robin)
    await qotd.say(qotd.kim)
    assert "1. **Robin** · 2 in a row\n2. **Kim** · 1 in a row" == (await qotd.command("qotd top", qotd.kim)).last
    assert "streak of **2**" in (await qotd.press("streak", qotd.robin)).last
    assert "**Robin** has" in (await qotd.command("qotd streak", qotd.kim, member=qotd.robin)).last
    assert "waits for your answer" in (await qotd.press("streak", qotd.alex)).last
    status, body = await qotd.call("GET", "/members?by=answers")
    assert status == 200 and [one["name"] for one in body["members"]] == ["Robin", "Kim"]
    assert (await qotd.call("GET", "/members?by=age"))[0] == 400
    qotd.guild.members.remove(qotd.robin)
    assert [one["name"] for one in await qotd.service.top("streak", 5)] == ["Kim"]
    await qotd.call("POST", "/members/reset", {})
    assert await qotd.service.top("answers", 5) == []


# ------------------------------------------------------- questions by members

async def test_suggest_and_approve(qotd):
    answer = await qotd.suggest(question="What is [free](https://bad.example) **here**?", answers="This\nThat\n")
    assert "Staff will look" in answer.last
    (message,) = qotd.staff_room.messages
    assert message.buttons == ["Approve", "Approve and ask next", "Edit", "Deny"]
    question = await qotd.waiting()
    assert "Only staff" in (await qotd.press("approve", qotd.robin, question["id"])).last
    form = (await qotd.press("edit", qotd.alex, question["id"])).modal
    assert form.question.default == question["text"]
    await qotd.send(form, qotd.alex, question="What is [new](https://bad.example)?", answers="This\nThat",
                    category="Odd")
    assert "new" in message.embed.description
    assert "next question" in (await qotd.press("first", qotd.alex, question["id"])).last
    assert message.view is None and "Approved by Alex" in message.embed.fields[-1].value
    assert "was approved" in qotd.robin.inbox[0]
    assert "already decided" in (await qotd.press("approve", qotd.alex, question["id"])).last
    await qotd.ask()
    embed = qotd.channel.messages[0].embed
    assert "\\[new](" in embed.description or "](" not in embed.description
    assert embed.fields[0].value == f"<@{qotd.robin.id}>"


async def test_deny_with_a_reason(qotd):
    await qotd.suggest()
    question = await qotd.waiting()
    form = (await qotd.press("deny", qotd.alex, question["id"])).modal
    qotd.alex.roles.clear()
    assert "Only staff" in (await qotd.send(form, qotd.alex, reason="No")).last
    status, _ = await qotd.call("POST", "/questions/decide",
                                {"id": str(question["id"]), "approve": False, "reason": "Too *short*"})
    assert status == 200 and await qotd.store.get(question["id"]) is None
    assert "not approved" in qotd.robin.inbox[0] and "Too \\*short\\*" in qotd.robin.inbox[0]


async def test_limits_for_suggestions(qotd):
    await qotd.suggest()
    assert "in 60 minutes" in (await qotd.command("qotd suggest", qotd.robin)).last
    await qotd.set(cooldown=0, pending=2)
    assert "already" in (await qotd.suggest(question="what is your favourite COLOUR")).last
    await qotd.suggest(question="Another question?")
    assert "2 of your questions" in (await qotd.command("qotd suggest", qotd.robin)).last
    role = qotd.guild.role("Trusted")
    await qotd.set(suggest_role_id=role.id)
    assert "do not have the role" in (await qotd.command("qotd suggest", qotd.kim)).last
    qotd.channel.deny(qotd.kim, "view_channel")
    assert "once you can see" in (await qotd.press("new", qotd.kim)).last
    await qotd.set(suggestions="off")
    assert "turned off" in (await qotd.command("qotd suggest", qotd.admin)).last


async def test_two_forms_at_once_keep_to_the_limit(qotd):
    await qotd.set(cooldown=0, pending=1)
    forms = [(await qotd.command("qotd suggest", qotd.robin)).modal for _ in range(2)]
    await asyncio.gather(*(qotd.send(form, qotd.robin, question=f"Question number {number}?", answers="")
                           for number, form in enumerate(forms)))
    assert (await qotd.store.counts())["waiting"] == 1


async def test_added_right_away(qotd):
    await qotd.set(suggestions="direct")
    assert "on the list" in (await qotd.suggest()).last
    await qotd.set(suggestions="check")
    assert "on the list" in (await qotd.suggest(qotd.alex, "Staff need no check?")).last
    assert qotd.staff_room.messages == []


async def test_filters_of_moderation(qotd, monkeypatch):
    async def objects(bot, text, log):
        return "bad" in text
    monkeypatch.setattr(modules(qotd, "neighbour"), "objects", objects)
    assert "filters" in (await qotd.suggest(question="What now?", answers="bad\ngood")).last
    assert (await qotd.store.counts())["waiting"] == 0


# ----------------------------------------------------------------------- page

async def test_lists_and_export(qotd):
    text = "# Food\n1. Best soup?\n- Pizza? | Yes | No\nBest soup?\nab\nOne answer? | Yes\n\n* Cake?"
    status, body = await qotd.call("POST", "/questions/import", {"text": text, "category": ""})
    assert status == 200 and (body["added"], body["known"], len(body["bad"])) == (3, 1, 2), body
    assert "Line 5" in body["bad"][0]
    _, exported = await qotd.call("GET", "/questions/export")
    assert "# Food" in exported["text"] and "- Pizza? | Yes | No" in exported["text"]
    before = [(one["text"], one["answers"], one["category"]) for one in await qotd.store.everything()]
    await qotd.call("POST", "/questions/clear", {"category": "Food"})
    assert (await qotd.store.counts())["all"] == 4
    await qotd.call("POST", "/questions/clear", {"category": ""})
    assert (await qotd.store.counts())["all"] == 0
    assert (await qotd.call("POST", "/questions/import", {"text": exported["text"]}))[1]["added"] == 7
    assert [(one["text"], one["answers"], one["category"]) for one in await qotd.store.everything()] == before


async def test_library(qotd):
    library = modules(qotd, "library")
    _, body = await qotd.call("GET", "/overview")
    assert sum(one["count"] for one in body["library"]) == library.SIZE
    assert (await qotd.call("POST", "/library", {"categories": ["Food"]}))[1]["added"] == len(library.LIBRARY["Food"])
    assert (await qotd.call("POST", "/library", {"categories": ["Food"]}))[1]["added"] == 0
    await qotd.service.add_library(None)
    assert (await qotd.store.counts())["all"] >= library.SIZE
    check = modules(qotd, "service").check
    for category, questions in library.LIBRARY.items():
        for question, answers in questions:
            assert check(question, category, answers)["answers"] == answers


async def test_change_order_and_delete(qotd):
    _, body = await qotd.call("GET", "/questions?filter=upcoming")
    ids = [one["id"] for one in body["questions"]]
    assert (await qotd.call("POST", "/questions/next", {"id": ids[2]}))[0] == 200
    _, body = await qotd.call("GET", "/questions?filter=upcoming&search=question%3F")
    assert [one["text"] for one in body["questions"]] == ["First question?", "Second question?", "Fourth question?"]
    assert (await qotd.service.upcoming(1))[0]["text"] == "Tea or coffee?"
    change = {"id": ids[0], "text": "Second question?", "category": "", "answers": []}
    assert (await qotd.call("POST", "/questions/change", change))[0] == 409
    _, one = await qotd.call("POST", "/questions/change", {**change, "text": "FIRST question?", "answers": ["A", "B"]})
    assert one["text"] == "FIRST question?" and one["answers"] == ["A", "B"]
    assert (await qotd.call("POST", "/questions/delete", {"id": ids[0]}))[0] == 200
    assert (await qotd.call("POST", "/questions/delete", {"id": ids[0]}))[0] == 404


@pytest.mark.parametrize(("path", "body"), [
    ("/questions", {}), ("/questions", {"text": 1}), ("/questions", {"text": "x" * 301}),
    ("/questions", {"text": "ab"}),
    ("/questions", {"text": "Good one?", "answers": "x"}), ("/questions", {"text": "Good one?", "answers": [1, 2]}),
    ("/questions", {"text": "Good one?", "answers": ["x" * 56, "b"]}),
    ("/questions", {"text": "Good one?", "first": 1}),
    ("/questions", {"text": "Good one?", "answers": [str(number) for number in range(11)]}),
    ("/questions", {"text": "Bad \ud800 one?"}), ("/questions", {"text": "Good one?", "category": "x" * 41}),
    ("/questions/next", {"id": 1}), ("/questions/delete", {"id": "-1"}), ("/questions/decide", {"id": "1"}),
    ("/questions/clear", {}), ("/questions/import", {"text": None}), ("/library", {"categories": ["Nope"]}),
    ("/library", {"categories": [[]]}), ("/library", {}), ("/library", {"categories": "Food"}), ("/questions", []),
])
async def test_bad_requests(qotd, path, body):
    status, answer = await qotd.call("POST", path, body)
    assert status == 400 and answer["message"]
    assert (await qotd.store.counts())["all"] == 4


async def test_not_connected(qotd):
    await qotd.ask()
    qotd.bot.online.clear()
    for path in ("/overview", "/questions", "/settings"):
        assert (await qotd.call("GET", path))[0] == 200
    assert (await qotd.call("POST", "/post", {}))[0] == 503
    assert (await qotd.call("GET", "/members"))[0] == 503


async def test_admin_commands_need_manage_server(qotd):
    for name in ("post", "skip", "queue", "pause", "resume"):
        assert "Manage Server" in (await qotd.command(f"qotd-admin {name}", qotd.robin)).last
    added = await qotd.command("qotd-admin add", qotd.admin, question="Yes or no?", answers="Yes | No", ask_next=True)
    assert "as the next one" in added.last
    assert (await qotd.service.upcoming(1))[0]["answers"] == ["Yes", "No"]
    assert "1. Yes or no?" in (await qotd.command("qotd-admin queue", qotd.admin)).last
    assert "Left out: Yes or no?" in (await qotd.command("qotd-admin skip", qotd.admin)).last


async def test_reload_and_untrusted_source(qotd):
    for _ in range(2):
        assert await qotd.registry.unload("qotd")
        assert endpoints.declared() == [] and qotd.bot.tree.get_commands() == []
        await qotd.load()
    assert await qotd.registry.unload("qotd")
    qotd.doppler.set_trusted(False)
    await qotd.load()
    assert endpoints.declared() == []
    await qotd.ask()
    assert len(qotd.channel.messages) == 1


async def test_a_newer_database_is_left_alone(qotd):
    await qotd.store.db.execute("PRAGMA user_version = 99")
    await qotd.registry.unload("qotd")
    assert not await qotd.registry.load("qotd")
    assert qotd.bot.tree.get_commands() == [] and endpoints.declared() == []
