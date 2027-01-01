"""Events: places, the waiting list, reminders, repeating, commands and the page's endpoints."""

import asyncio
import importlib
import time
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
import fakes
import pytest
from conftest import ROOT
from test_giveaways import Channel, Person

from dopplerbot.plugins import endpoints

MINUTE, HOUR, DAY = 60, 3600, 86400
BERLIN = ZoneInfo("Europe/Berlin")


class Voice(discord.VoiceChannel):
    category = None

    def __init__(self, guild, name):
        self.guild, self.id, self.name = guild, fakes.next_id(), name


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.channel, self.voice = Channel(self.guild, "events"), Voice(self.guild, "Game Night")
        self.guild.channels += [self.channel, self.voice]
        self.role, self.other = self.guild.role("Gamers"), self.guild.role("Artists")
        self.staff = Person(self.guild, "Alex", manage_guild=True)

    plugin = property(lambda self: self.doppler.registry.loaded["events"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    posts = property(lambda self: self.channel.messages)

    def module(self, name):
        return importlib.import_module(type(self.plugin).__module__.rpartition(".")[0] + "." + name)

    async def load(self):
        assert await self.doppler.registry.load("events"), self.doppler.registry.errors
        # The tests decide when the clock ticks.
        self.service._task.cancel()
        return self

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/events{path}", **options) as response:
            return response.status, await response.json()

    async def set(self, **values):
        status, body = await self.call("PUT", "/settings", {"values": values})
        assert status == 200, body

    def spec(self, **values):
        return {"channel_id": str(self.channel.id), "title": "Game night"} | values

    async def ask(self, event, ahead=2 * DAY):
        return await self.call("POST", "/events/create", {"event": event, "starts_at": int(time.time()) + ahead})

    async def create(self, ahead=2 * DAY, **values):
        status, body = await self.ask(self.spec(**values), ahead)
        assert status == 200, body
        return body["id"]

    async def act(self, action, event_id, **values):
        return await self.call("POST", f"/events/{action}", {"id": event_id, **values})

    async def press(self, user, event_id, kind="enter"):
        interaction = fakes.Interaction(user, self.channel)
        interaction.type = discord.InteractionType.component
        interaction.data = {"custom_id": f"events:{kind}:{event_id}"}
        for listener in self.bot.extra_events["on_interaction"]:
            await listener(interaction)
        return interaction.last

    async def crowd(self, event_id, number):
        people = [Person(self.guild, f"Player {index}") for index in range(number)]
        for person in people:
            await self.press(person, event_id)
        return people

    async def shown(self, event_id):
        _, body = await self.call("GET", "/overview")
        return next(shown for shown in body["events"] if shown["id"] == event_id)

    async def state(self, event_id):
        signups = await self.store.signups(int(event_id))
        return signups["going"], signups["waiting"]

    async def begin_in(self, event_id, seconds):
        """Move the start without telling anybody, as if time had passed."""
        await self.store.change(int(event_id), starts_at=int(time.time()) + seconds)

    async def settle(self, now=None):
        """Let the clock do everything that is due right away."""
        for _ in range(30):
            if await self.service.tick(now) > 0.5:
                break

    async def command(self, name, user=None, **arguments):
        interaction = fakes.Interaction(user or self.staff, self.channel)
        cog = self.bot.get_cog("EventCog")
        command = {command.name: command for command in cog.walk_app_commands()}[name]
        try:
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


@pytest.fixture
async def plan(doppler, http):
    doppler.install(ROOT / "events")
    return await Harness(doppler, http).load()


def fields(post):
    return {field.name: field.value for field in post.embed.fields}


# ----------------------------------------------------- signing up and places

async def test_post(plan):
    event_id = await plan.create(text="Bring snacks", voice_id=str(plan.voice.id), place="Our server", places=10,
                                 mention=str(plan.role.id), roles=[str(plan.other.id)], length=150, repeat=7,
                                 closes=60, colour="#FF0000")
    (post,) = plan.posts
    assert post.content == plan.role.mention and [role.id for role in post.allowed_mentions.roles] == [plan.role.id]
    assert post.allowed_mentions.everyone is False and post.buttons == ["Sign up", "Leave"]
    assert post.embed.title == "📅 Game night" and post.embed.colour.value == 0xFF0000
    for part in ("Bring snacks", f"<#{plan.voice.id}> · Our server", "2 hours 30 minutes", "Every week",
                 plan.other.mention, "Sign up by"):
        assert part in post.embed.description
    assert fields(post) == {"✅ Going (0 of 10)": "Nobody yet"}
    # The cog answers the buttons. A view that discord.py keeps would answer as well.
    assert not plan.bot._connection._view_store._views.get(post.id)
    assert (await plan.shown(event_id))["posted"] is True


async def test_sign_up_and_leave(plan):
    event_id = await plan.create()
    robin = Person(plan.guild, "Robin")
    assert "You are signed up" in await plan.press(robin, event_id)
    assert "already signed up" in await plan.press(robin, event_id)
    await plan.settle()
    assert fields(plan.posts[0]) == {"✅ Going (1)": robin.mention}
    assert "You left" in await plan.press(robin, event_id, "leave")
    assert "not signed up" in await plan.press(robin, event_id, "leave")
    assert "does not exist" in await plan.press(robin, 999)
    assert await plan.state(event_id) == ([], [])


async def test_waiting_list(plan):
    event_id = await plan.create(places=2)
    first, second, third, fourth = await plan.crowd(event_id, 4)
    assert await plan.state(event_id) == ([first.id, second.id], [third.id, fourth.id])
    assert "number 2 on the waiting list" in await plan.press(fourth, event_id)
    await plan.settle()
    assert plan.posts[0].buttons == ["Join the waiting list", "Leave"]
    assert fields(plan.posts[0])["🪑 Waiting list (2)"] == f"{third.mention} {fourth.mention}"

    await plan.press(first, event_id, "leave")
    assert await plan.state(event_id) == ([second.id, third.id], [fourth.id])
    await plan.settle()
    news = plan.posts[-1]
    assert "A place became free" in news.content and [user.id for user in news.allowed_mentions.users] == [third.id]
    assert news.reference.message_id == plan.posts[0].id and len(plan.posts) == 2
    # Leaving the waiting list frees no place.
    await plan.press(fourth, event_id, "leave")
    assert await plan.state(event_id) == ([second.id, third.id], [])


async def test_full_without_a_waiting_list(plan):
    event_id = await plan.create(places=1, waitlist=False)
    robin, kim = await plan.crowd(event_id, 2)
    assert await plan.state(event_id) == ([robin.id], [])
    assert "All places are taken" in await plan.press(kim, event_id)
    await plan.settle()
    assert plan.posts[0].buttons == ["Full", "Leave"]


async def test_simultaneous_sign_ups_do_not_overbook(plan):
    event_id = await plan.create(places=3)
    people = [Person(plan.guild, f"Player {index}") for index in range(12)]
    await asyncio.gather(*(plan.press(person, event_id) for person in people))
    going, waiting = await plan.state(event_id)
    assert len(going) == 3 and len(waiting) == 9
    await asyncio.gather(*(plan.press(SimpleNamespace(id=user_id, guild=plan.guild, guild_permissions=None),
                                      event_id, "leave") for user_id in going))
    left, still = await plan.state(event_id)
    assert left == waiting[:3] and still == waiting[3:]


async def test_more_places_let_the_waiting_list_in(plan):
    event_id = await plan.create(places=1)
    people = await plan.crowd(event_id, 4)
    starts_at = (await plan.shown(event_id))["starts_at"]
    assert (await plan.act("save", event_id, event=plan.spec(places=3), starts_at=starts_at))[0] == 200
    assert await plan.state(event_id) == ([person.id for person in people[:3]], [people[3].id])
    # Fewer places take nobody's place away.
    await plan.act("save", event_id, event=plan.spec(places=2), starts_at=starts_at)
    assert len((await plan.state(event_id))[0]) == 3
    await plan.press(people[0], event_id, "leave")
    assert await plan.state(event_id) == ([people[1].id, people[2].id], [people[3].id])
    await plan.act("save", event_id, event=plan.spec(places=0), starts_at=starts_at)
    assert (await plan.state(event_id))[1] == []


async def test_requirements(plan):
    event_id = await plan.create(roles=[str(plan.role.id), str(plan.other.id)])
    assert "You need the role" in await plan.press(Person(plan.guild, "Kim"), event_id)
    assert "signed up" in await plan.press(Person(plan.guild, "Robin", roles=[plan.other]), event_id)
    pending = Person(plan.guild, "Pending", roles=[plan.role])
    pending.pending = True
    assert "rules" in await plan.press(pending, event_id)


async def test_verifier_has_to_be_considered(plan):
    running = await plan.create()
    plan.doppler.install(ROOT / "verifier")
    status, body = await plan.ask(plan.spec())
    assert status == 400 and "Verifier" in body["message"]
    robin = Person(plan.guild, "Robin")
    assert "Nobody can sign up" in await plan.press(robin, running)
    await plan.set(who="role", need_role_id=str(plan.role.id))
    assert "You need the role" in await plan.press(robin, running)
    robin.roles.append(plan.role)
    assert "You are signed up" in await plan.press(robin, running)
    await plan.set(who="always")
    assert "You are signed up" in await plan.press(Person(plan.guild, "Kim"), running)


async def test_members_who_leave_the_server_free_their_place(plan):
    event_id, past = await plan.create(places=1), await plan.create()
    robin, kim, sam = await plan.crowd(event_id, 3)
    await plan.press(robin, past)
    await plan.begin_in(past, -HOUR)
    plan.guild.members.remove(robin)
    for listener in plan.bot.extra_events["on_member_remove"]:
        await listener(robin)
    assert await plan.state(event_id) == ([kim.id], [sam.id])
    assert await plan.state(past) == ([robin.id], [])
    # Also when the bot was not there to see it.
    plan.guild.members.remove(kim)
    plan.service._clean_at = 0
    await plan.settle()
    assert await plan.state(event_id) == ([sam.id], [])


async def test_remove(plan):
    event_id = await plan.create(places=1)
    robin, kim = await plan.crowd(event_id, 2)
    assert (await plan.act("remove", event_id, member=str(robin.id)))[0] == 200
    assert await plan.state(event_id) == ([kim.id], [])
    status, body = await plan.act("remove", event_id, member=str(robin.id))
    assert status == 400 and "not signed up" in body["message"]
    assert "off the list" in await plan.command("remove", event=event_id, member=kim)


# -------------------------------------------------------------------- clock

async def test_phases(plan):
    event_id = await plan.create(closes=30, length=60)
    robin, kim = Person(plan.guild, "Robin"), Person(plan.guild, "Kim")
    await plan.press(robin, event_id)
    await plan.begin_in(event_id, 20 * MINUTE)
    assert "closed" in await plan.press(kim, event_id)
    await plan.settle()
    assert plan.posts[0].buttons == ["Leave"] and "Sign-ups are closed" in plan.posts[0].embed.description
    await plan.begin_in(event_id, -MINUTE)
    for kind in ("enter", "leave"):
        assert "already started" in await plan.press(kim if kind == "enter" else robin, event_id, kind)
    await plan.settle()
    assert plan.posts[0].buttons == [] and "Started" in plan.posts[0].embed.description
    await plan.begin_in(event_id, -61 * MINUTE)
    await plan.settle()
    assert "is over" in plan.posts[0].embed.description and (await plan.shown(event_id))["status"] == "ended"
    assert "over" in await plan.press(kim, event_id)
    assert await plan.state(event_id) == ([robin.id], []) and len(plan.posts) == 1


async def test_reminders(plan):
    event_id = await plan.create(reminders=[1440, 60, 0], places=2)
    robin, kim, sam = await plan.crowd(event_id, 3)
    starts_at = (await plan.shown(event_id))["starts_at"]
    for seconds, expected in ((DAY + 5, 0), (DAY, 1), (DAY - 30, 1), (HOUR, 2), (0, 3), (-30, 3)):
        await plan.settle(starts_at - seconds)
        assert len(plan.posts) == 1 + expected, seconds
    day, hour, start = plan.posts[1:]
    assert f"<t:{starts_at}:F>" in day.content and f"<t:{starts_at}:R>" in hour.content
    assert "starts now" in start.content
    # Not those who are only waiting.
    for post in (day, hour, start):
        assert {user.id for user in post.allowed_mentions.users} == {robin.id, kim.id}
        assert sam.mention not in post.content and post.allowed_mentions.everyone is False


async def test_missed_reminders(plan):
    event_id, late = await plan.create(reminders=[1440, 60]), await plan.create(reminders=[60, 0])
    for one in (event_id, late):
        await plan.crowd(one, 1)
    await plan.settle(time.time() + 2 * DAY - 10 * MINUTE)
    assert len(plan.posts) == 4, "one reminder each, although two were due"
    await plan.settle(time.time() + 2 * DAY + 20 * MINUTE)
    assert len(plan.posts) == 4, "too late to say that it starts"


async def test_reminders_before_the_event_was_created_are_not_sent(plan):
    event_id = await plan.create(ahead=30 * MINUTE, reminders=[1440, 60, 10])
    await plan.crowd(event_id, 1)
    await plan.settle()
    assert len(plan.posts) == 1


async def test_private_reminders(plan):
    await plan.set(notify_by="private")
    event_id = await plan.create(reminders=[60])
    people = await plan.crowd(event_id, 12)
    for person in people[:10]:
        person.letters = []
    await plan.settle(time.time() + 2 * DAY - 30 * MINUTE)
    for person in people[:10]:
        assert len(person.letters) == 1 and f"/{plan.posts[0].id}" in person.letters[0]
    # The others do not accept private messages.
    assert len(plan.posts) == 2
    assert {user.id for user in plan.posts[1].allowed_mentions.users} == {person.id for person in people[10:]}


async def test_many_members_are_reminded_in_several_messages(plan):
    event_id = await plan.create(reminders=[60])
    people = [Person(plan.guild, f"Player {index}") for index in range(120)]
    await plan.store.db.executemany(
        "INSERT INTO signups (event_id, user_id, state, signed_at) VALUES (?, ?, 'going', 1)",
        [(int(event_id), person.id) for person in people])
    await plan.store.change(int(event_id), stale=True)
    await plan.settle(time.time() + 2 * DAY - 30 * MINUTE)
    told = [user.id for post in plan.posts[1:] for user in post.allowed_mentions.users]
    assert told == [person.id for person in people] and len(plan.posts) == 4
    assert all(len(post.content) <= 2000 for post in plan.posts[1:])
    assert len(fields(plan.posts[0])["✅ Going (120)"]) <= 1024


async def test_discord_refuses_a_reminder(plan):
    event_id = await plan.create(reminders=[60])
    (robin,) = await plan.crowd(event_id, 1)
    now = time.time() + 2 * DAY - 30 * MINUTE
    plan.channel.send_error = fakes.forbidden()
    await plan.settle(now)
    assert "could not be told" in (await plan.shown(event_id))["problem"]
    plan.channel.send_error = None
    await plan.settle(now + 10)
    assert len(plan.posts) == 1   # Not before the next attempt is due.
    await plan.settle(now + 301)
    assert robin.mention in plan.posts[-1].content and (await plan.shown(event_id))["problem"] is None


async def test_card_is_not_updated_for_every_press(plan):
    event_id = await plan.create()
    await plan.crowd(event_id, 1)
    await plan.settle()
    await plan.crowd(event_id, 2)
    await plan.settle()
    assert "✅ Going (1)" in fields(plan.posts[0])
    await plan.settle(time.time() + 11)
    assert "✅ Going (3)" in fields(plan.posts[0])


async def test_failed_update_is_tried_again(plan):
    event_id = await plan.create()
    await plan.crowd(event_id, 1)
    plan.channel.edit_error = fakes.http_error(discord.HTTPException, 500)
    await plan.settle()
    plan.channel.edit_error = None
    await plan.settle(time.time() + 11)
    assert "✅ Going (0)" in fields(plan.posts[0])
    await plan.settle(time.time() + 301)
    assert "✅ Going (1)" in fields(plan.posts[0])


async def test_clock_runs_by_itself(doppler, http):
    doppler.install(ROOT / "events")
    plan = Harness(doppler, http)
    assert await doppler.registry.load("events")
    event_id = await plan.create(length=5)
    await plan.begin_in(event_id, -HOUR)
    plan.service.wake()
    for _ in range(200):
        await asyncio.sleep(0.01)
        if "is over" in plan.posts[0].embed.description:
            break
    assert "is over" in plan.posts[0].embed.description


async def test_waits_until_members_are_known(plan):
    event_id = await plan.create()
    await plan.begin_in(event_id, -DAY)
    plan.guild.chunked = False
    await plan.settle()
    assert (await plan.store.get(int(event_id)))["status"] == "open"


# ---------------------------------------------------------------- repeating

async def test_repeating(plan):
    event_id = await plan.create(repeat=7, places=5, mention=str(plan.role.id))
    await plan.crowd(event_id, 2)
    await plan.begin_in(event_id, -3 * HOUR)
    await plan.settle()
    _, body = await plan.call("GET", "/overview")
    old, new = body["events"]
    assert old["status"] == "ended" and old["going"] == 2
    assert new["status"] == "open" and new["going"] == 0 and new["posted"] and new["spec"] == old["spec"]
    assert new["starts_at"] == (old["starts_at"] + 7 * DAY) // 60 * 60 and len(plan.posts) == 2
    assert plan.posts[1].content == plan.role.mention and plan.posts[1].buttons == ["Sign up", "Leave"]


async def test_repeating_after_a_long_break(plan):
    event_id = await plan.create(repeat=1, closes=HOUR // 60)
    await plan.begin_in(event_id, -10 * DAY - 30 * MINUTE)
    await plan.settle()
    _, body = await plan.call("GET", "/overview")
    assert len(body["events"]) == 2 and body["events"][1]["phase"] == "open"


async def test_next_one_cannot_be_posted(plan):
    event_id = await plan.create(repeat=7)
    await plan.begin_in(event_id, -3 * HOUR)
    plan.channel.send_error = fakes.forbidden()
    await plan.settle()
    shown = await plan.shown(str(int(event_id) + 1))
    assert shown["posted"] is False and "not posted yet" in shown["problem"]
    plan.channel.send_error = None
    await plan.settle(time.time() + 301)
    shown = await plan.shown(str(int(event_id) + 1))
    assert shown["posted"] is True and shown["problem"] is None and len(plan.posts) == 2
    await plan.settle(time.time() + 700)
    assert len(plan.posts) == 2


@pytest.mark.parametrize("skip", [True, False])
async def test_cancel_a_repeating_event(plan, skip):
    event_id = await plan.create(repeat=7, places=1)
    robin, kim = await plan.crowd(event_id, 2)
    starts_at = (await plan.shown(event_id))["starts_at"]
    assert (await plan.act("cancel", event_id, skip=skip))[0] == 200
    assert plan.posts[0].buttons == [] and "Cancelled" in plan.posts[0].embed.description
    await plan.settle()
    told = next(post for post in plan.posts if "was cancelled" in (post.content or ""))
    assert {user.id for user in told.allowed_mentions.users} == {robin.id, kim.id}
    _, body = await plan.call("GET", "/overview")
    assert [event["status"] for event in body["events"]] == ["cancelled", "open"][:1 + skip]
    if skip:
        following = body["events"][1]
        assert following["starts_at"] == (starts_at + 7 * DAY) // 60 * 60
        assert following["posted"] and len(plan.posts) == 3


async def test_times_keep_when_the_clocks_change(plan):
    when = plan.module("when")
    start = datetime(2027, 3, 22, 20, 0, tzinfo=BERLIN).timestamp()
    following = when.following(int(start), 7, BERLIN, start)
    assert datetime.fromtimestamp(following, BERLIN) == datetime(2027, 3, 29, 20, 0, tzinfo=BERLIN)
    assert following - start == 7 * DAY - HOUR
    autumn = datetime(2027, 10, 25, 20, 0, tzinfo=BERLIN).timestamp()
    # Shortly after the time at which a week of 168 hours would be over.
    assert when.following(int(autumn), 7, BERLIN, autumn + 7 * DAY + 60) == autumn + 7 * DAY + HOUR


# ------------------------------------------------------------------ changing

async def test_new_time(plan):
    event_id = await plan.create(reminders=[1440], places=1)
    robin, kim = await plan.crowd(event_id, 2)
    starts_at = (await plan.shown(event_id))["starts_at"]
    status, _ = await plan.act("save", event_id, event=plan.spec(reminders=[1440], places=1, text="New"),
                               starts_at=starts_at)
    await plan.settle()
    assert status == 200 and "New" in plan.posts[0].embed.description and len(plan.posts) == 1
    moved = starts_at + 7 * DAY
    await plan.act("save", event_id, event=plan.spec(reminders=[1440], places=1), starts_at=moved)
    await plan.settle()
    assert "new time" in plan.posts[-1].content and f"<t:{moved}:F>" in plan.posts[-1].content
    assert {user.id for user in plan.posts[-1].allowed_mentions.users} == {robin.id, kim.id}
    await plan.settle(moved - DAY + 5)
    assert "starts" in plan.posts[-1].content and len(plan.posts) == 3


async def test_what_cannot_be_changed(plan):
    event_id = await plan.create()
    other = Channel(plan.guild, "other")
    plan.guild.channels.append(other)
    starts_at = (await plan.shown(event_id))["starts_at"]
    status, body = await plan.act("save", event_id, event=plan.spec(channel_id=str(other.id)), starts_at=starts_at)
    assert status == 400 and "stays in its channel" in body["message"]
    assert (await plan.act("save", event_id, event=plan.spec(), starts_at=int(time.time())))[0] == 400
    await plan.begin_in(event_id, -HOUR)
    status, body = await plan.act("save", event_id, event=plan.spec(), starts_at=starts_at)
    assert status == 400 and "already started" in body["message"]
    running = (await plan.shown(event_id))["starts_at"]
    assert (await plan.act("save", event_id, event=plan.spec(length=300), starts_at=running))[0] == 200


async def test_cancel_and_delete(plan):
    event_id = await plan.create()
    await plan.crowd(event_id, 2)
    assert (await plan.act("delete", event_id))[0] == 400
    assert (await plan.act("cancel", event_id, skip=True))[0] == 400
    assert (await plan.act("cancel", event_id, skip="yes"))[0] == 400
    assert (await plan.act("cancel", event_id))[0] == 200
    for action in ("cancel", "post-again"):
        assert (await plan.act(action, event_id))[0] == 400
    assert "cancelled" in await plan.press(Person(plan.guild, "Late"), event_id)
    assert (await plan.act("delete", event_id))[0] == 200
    assert await plan.state(event_id) == ([], []) and await plan.store.notices() == []
    assert (await plan.act("cancel", event_id))[0] == 404


async def test_cancel_after_the_start_tells_nobody(plan):
    event_id = await plan.create()
    await plan.crowd(event_id, 2)
    await plan.begin_in(event_id, -MINUTE)
    await plan.act("cancel", event_id)
    await plan.settle()
    assert len(plan.posts) == 1


@pytest.mark.parametrize("bulk", [True, False])
async def test_deleted_message_can_be_posted_again(plan, bulk):
    event_id = await plan.create(mention="everyone")
    (robin,) = await plan.crowd(event_id, 1)
    post = plan.posts.pop()
    kind, payload = ("raw_bulk_message_delete", {"message_ids": {1, post.id}}) if bulk else (
        "raw_message_delete", {"message_id": post.id})
    for listener in plan.bot.extra_events[f"on_{kind}"]:
        await listener(SimpleNamespace(channel_id=plan.channel.id, **payload))
    shown = await plan.shown(event_id)
    assert shown["posted"] is False and "deleted" in shown["problem"]
    assert (await plan.act("post-again", event_id))[0] == 200
    assert plan.posts[0].content is None and fields(plan.posts[0]) == {"✅ Going (1)": robin.mention}
    assert (await plan.act("post-again", event_id))[0] == 400


async def test_message_deleted_unnoticed(plan):
    event_id = await plan.create()
    plan.posts.clear()
    await plan.crowd(event_id, 1)
    await plan.settle()
    assert (await plan.shown(event_id))["posted"] is False


async def test_failed_start_leaves_nothing(plan):
    plan.channel.send_error = fakes.forbidden()
    assert (await plan.ask(plan.spec()))[0] == 403 and await plan.store.all() == []


async def test_old_events_are_forgotten(plan):
    old, recent, running = [await plan.create() for _ in range(3)]
    for event_id in (old, recent):
        await plan.crowd(event_id, 1)
        await plan.act("cancel", event_id)
    await plan.store.change(int(old), closed_at=int(time.time()) - 31 * DAY)
    plan.service._clean_at = 0
    await plan.settle()
    assert [event["id"] for event in await plan.store.all()] == [int(recent), int(running)]
    assert await plan.state(old) == ([], [])


async def test_restart_keeps_everything(plan):
    event_id = await plan.create(places=1)
    await plan.crowd(event_id, 2)
    await plan.store.add(plan.spec(), 0, 0, 0)   # The bot stopped while it was posting this one.
    assert await plan.doppler.registry.reload("events"), plan.doppler.registry.errors
    plan.service._task.cancel()
    assert len(await plan.store.all()) == 1
    assert "number 2" in await plan.press(Person(plan.guild, "Robin"), event_id)
    assert [command.name for command in plan.bot.tree.get_commands()].count("event") == 1


# ------------------------------------------------------------------ commands

async def test_create_command(plan):
    await plan.set(timezone="Europe/Berlin")
    answer = await plan.command("create", title="Quiz", start="tomorrow 20:00", length="1h 30m", places=4,
                                text="One\\nTwo", voice=plan.voice, notify=plan.role, repeat=7)
    assert "is posted in" in answer
    event = (await plan.store.all())[0]
    assert datetime.fromtimestamp(event["starts_at"], BERLIN).strftime("%H:%M") == "20:00"
    assert event["spec"]["length"] == 90 and event["spec"]["repeat"] == 7 and event["host_id"] == plan.staff.id
    assert "One\nTwo" in plan.posts[0].embed.description and f"<@{plan.staff.id}>" in plan.posts[0].embed.description
    for wrong in ("soon", "25:00", "2027-02-30 20:00", "2020-01-01 20:00", "99999w", "9999-12-31 23:59", "20:0"):
        assert (await plan.command("create", title="Quiz", start=wrong)).startswith("❌"), wrong
    assert "how long" in await plan.command("create", title="Quiz", start="in 3h", length="long")


async def test_commands_need_permission(plan):
    event_id = await plan.create()
    robin = Person(plan.guild, "Robin")
    for name, arguments in (("create", {"title": "x", "start": "in 3h"}), ("cancel", {"event": event_id}),
                            ("remove", {"event": event_id, "member": robin})):
        assert "Manage Events" in await plan.command(name, robin, **arguments)
    plan.channel.deny(plan.staff, "send_messages")
    assert "cannot write" in await plan.command("create", title="x", start="in 3h")
    plan.channel.deny(plan.staff, "mention_everyone")
    plan.role.mentionable = False
    assert "cannot mention" in await plan.command("create", title="x", start="in 3h", notify=plan.role)
    assert "suggested events" in await plan.command("cancel", event="Game night")
    assert "is cancelled" in await plan.command("cancel", event=event_id)


async def test_events_command(plan):
    robin = Person(plan.guild, "Robin")
    assert "no events" in await plan.command("events", robin)
    event_id, waiting = await plan.create(title="First"), await plan.create(title="Second", places=1)
    await plan.press(robin, event_id)
    await plan.crowd(waiting, 1)
    await plan.press(robin, waiting)
    text = await plan.command("events", robin)
    assert "You are signed up" in text and "on the waiting list" in text and "1 of 1 going" in text
    plan.channel.deny(robin, "view_channel")
    assert "no events" in await plan.command("events", robin)
    interaction = fakes.Interaction(plan.staff, plan.channel)
    choices = await plan.bot.get_cog("EventCog")._running(interaction, "sec")
    assert [choice.value for choice in choices] == [waiting]


# --------------------------------------------------- the page and its requests

@pytest.mark.parametrize("values", [
    {"title": " "}, {"title": "x" * 201}, {"title": 1}, {"title": "\ud800"}, {"text": "x" * 1501}, {"place": []},
    {"image": "http://x.com/a.png"}, {"colour": "red"}, {"channel_id": 5}, {"channel_id": "1"}, {"voice_id": "1"},
    {"voice_id": None}, {"length": 4}, {"length": True}, {"length": 20161}, {"places": -1}, {"places": 1001},
    {"places": 1.5}, {"waitlist": 1}, {"closes": -1}, {"closes": 2880}, {"reminders": [True]}, {"reminders": [-1]},
    {"reminders": "1"}, {"reminders": [1, 2, 3, 4, 5, 6]}, {"roles": [1]}, {"roles": ["1"]}, {"mention": "1"},
    {"mention": ["none"]}, {"repeat": 2}, {"repeat": True}, {"repeat": []}, {"repeat": 1, "length": 1440},
    {"repeat": 1, "length": 1000, "closes": 440},
])
async def test_bad_events(plan, values):
    status, body = await plan.ask(plan.spec(**values))
    assert status == 400 and body["message"] and plan.posts == []


async def test_bad_requests(plan):
    for starts_at in (None, "1", True, 1.5, int(time.time()), int(time.time()) + 400 * DAY, 2**80):
        status, _ = await plan.call("POST", "/events/create", {"event": plan.spec(), "starts_at": starts_at})
        assert status == 400
    for event in (None, [], plan.spec(roles=[str(plan.guild.id)]), plan.spec(voice_id=str(plan.channel.id))):
        assert (await plan.ask(event))[0] == 400
    for bad in (1, None, "", "x", "٣", "9" * 16):
        assert (await plan.act("cancel", bad))[0] == 400
    assert (await plan.call("POST", "/events/cancel", data=b"{"))[0] == 400
    assert (await plan.call("POST", "/events/cancel", data=b"x" * 70_000))[0] == 413
    for query in ("", "?id=x", "?id=1&offset=-1"):
        assert (await plan.call("GET", f"/people{query}"))[0] == 400
    assert (await plan.call("GET", "/people?id=1"))[0] == 404
    status, body = await plan.call("PUT", "/settings", {"values": {"timezone": "Mars"}})
    assert status == 400 and "time zone" in body["message"]


async def test_unknown_time_zone_from_dopplers_form(plan):
    await plan.plugin.settings.set("timezone", "Mars")
    _, body = await plan.call("GET", "/overview")
    assert body["zone"] == "UTC" and "does not exist" in body["zone_problem"]


async def test_missing_permissions_and_limit(plan):
    plan.channel.deny(plan.guild.me, "embed_links")
    status, body = await plan.ask(plan.spec())
    assert status == 403 and "Embed Links" in body["message"]
    _, options = await plan.call("GET", "/options")
    assert options["channels"] == [{"id": str(plan.channel.id), "name": "events", "category": "",
                                    "missing": ["Embed Links"]}]
    assert options["voice"] == [{"id": str(plan.voice.id), "name": "Game Night", "category": ""}]
    plan.channel.denied.clear()
    plan.module("service").MAX_OPEN = 1
    await plan.create()
    assert (await plan.ask(plan.spec()))[0] == 400


async def test_people_come_in_pages(plan):
    event_id = await plan.create(places=55)
    await plan.store.db.executemany(
        "INSERT INTO signups (event_id, user_id, state, signed_at) VALUES (?, ?, ?, 1)",
        [(int(event_id), number, "going" if number > 5 else "waiting") for number in range(1, 61)])
    _, body = await plan.call("GET", f"/people?id={event_id}&offset=50")
    assert body["total"] == 60
    assert [(person["id"], person["state"]) for person in body["people"]] == [
        *((str(number), "going") for number in range(56, 61)), *((str(number), "waiting") for number in range(1, 6))]


async def test_offline(plan):
    event_id = await plan.create()
    plan.bot.online.clear()
    assert (await plan.call("GET", "/options"))[0] == 503
    status, body = await plan.call("GET", "/overview")
    assert status == 200 and body["connected"] is False and len(body["events"]) == 1
    assert (await plan.act("cancel", event_id))[0] == 503
    plan.bot.online.set()
    assert (await plan.store.get(int(event_id)))["status"] == "open"


async def test_untrusted_source(doppler, http):
    doppler.install(ROOT / "events")
    doppler.set_trusted(False)
    await Harness(doppler, http).load()
    assert endpoints.declared() == []
    (entry,) = await doppler.registry.describe()
    assert "notify_by" in [field["key"] for field in entry["settings_schema"]]
