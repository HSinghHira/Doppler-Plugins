"""Scheduled Messages: working out the times, posting, commands and the page's endpoints."""

import asyncio
import importlib
import time
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import discord
import fakes
import pytest
from conftest import ROOT

from dopplerbot.plugins import endpoints

BERLIN = ZoneInfo("Europe/Berlin")
HOUR, DAY = 3600, 86400


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.guild.name, self.guild.member_count = "The {date} Tavern", 1284
        self.channel = self.guild.channel("news")
        self.role = self.guild.role("Gamers")
        self.staff = fakes.Member(self.guild, "Alex", manage_guild=True)

    plugin = property(lambda self: self.doppler.registry.loaded["scheduled"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    posts = property(lambda self: self.channel.messages)

    def module(self, name):
        return importlib.import_module(type(self.plugin).__module__.rpartition(".")[0] + "." + name)

    async def load(self):
        assert await self.doppler.registry.load("scheduled"), self.doppler.registry.errors
        # The tests decide when the clock ticks.
        self.service._task.cancel()
        return self

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/scheduled{path}", **options) as response:
            return response.status, await response.json()

    def spec(self, schedule=None, **values):
        day = datetime.now(UTC).date()
        schedule = {"start": day.replace(year=day.year + 1, day=1).isoformat(), "time": "18:00"} | (schedule or {})
        return {"channel_id": str(self.channel.id), "text": "Hello", "schedule": schedule} | values

    async def add(self, schedule=None, enabled=True, **values):
        status, body = await self.call("POST", "/messages/save",
                                       {"message": self.spec(schedule, **values), "enabled": enabled})
        assert status == 200, body
        return await self.store.get(int(body["id"]))

    async def row(self, message):
        return await self.store.get(message["id"])

    async def shown(self, message):
        _, body = await self.call("GET", "/overview")
        return next(shown for shown in body["messages"] if shown["id"] == str(message["id"]))

    async def command(self, name, user=None, **arguments):
        interaction = fakes.Interaction(user or self.staff, self.channel)
        cog = self.bot.get_cog("ScheduleCog")
        command = {command.name: command for command in cog.walk_app_commands()}[name]
        try:
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


@pytest.fixture
async def plan(doppler, http):
    doppler.install(ROOT / "scheduled")
    return await Harness(doppler, http).load()


# ---------------------------------------------------------------------- times

def at(*parts, zone=BERLIN):
    return int(datetime(*parts, tzinfo=zone).timestamp())


@pytest.fixture
def times(plan):
    """The next times of a schedule, as text on a clock in Berlin."""
    timing = plan.module("timing")

    def find(start, after, count=4, clock=(18, 0), **options):
        found = timing.coming(timing.Plan(date(*start), *clock, **options), BERLIN, at(*after), count)
        return [datetime.fromtimestamp(moment, BERLIN).strftime("%Y-%m-%d %H:%M") for moment in found]

    return find


def test_once_and_daily(times):
    assert times((2027, 1, 5), (2027, 1, 1)) == ["2027-01-05 18:00"]
    assert times((2027, 1, 5), (2027, 1, 5, 18)) == []
    # A schedule keeps its rhythm, however long ago it began.
    assert times((2020, 1, 1), (2027, 1, 1), 2, repeat="days", every=3) == ["2027-01-03 18:00", "2027-01-06 18:00"]
    assert times((2027, 1, 1), (2026, 1, 1), 9, repeat="days", until=date(2027, 1, 2)) == [
        "2027-01-01 18:00", "2027-01-02 18:00"]


def test_clock_changes(times):
    # 28 March 2027 has 23 hours and no 02:30; 31 October has 25 and two of them.
    assert times((2027, 3, 27), (2027, 3, 27), 3, repeat="days") == [
        "2027-03-27 18:00", "2027-03-28 18:00", "2027-03-29 18:00"]
    assert times((2027, 3, 27), (2027, 3, 27), 3, (2, 30), repeat="days") == [
        "2027-03-27 02:30", "2027-03-28 03:30", "2027-03-29 02:30"]
    assert times((2027, 10, 30), (2027, 10, 30), 3, (2, 30), repeat="days") == [
        "2027-10-30 02:30", "2027-10-31 02:30", "2027-11-01 02:30"]


def test_weekly(times):
    # 2027-01-06 is a Wednesday. Monday of that week is before the first day.
    assert times((2027, 1, 6), (2026, 12, 1), repeat="weeks", every=2, weekdays=(0, 4)) == [
        "2027-01-08 18:00", "2027-01-18 18:00", "2027-01-22 18:00", "2027-02-01 18:00"]


def test_monthly_and_yearly(times):
    def days(*arguments, **options):
        return [text[:10] for text in times(*arguments, **options)]

    assert days((2027, 1, 31), (2027, 1, 1), repeat="months") == [
        "2027-01-31", "2027-02-28", "2027-03-31", "2027-04-30"]
    assert days((2027, 1, 5), (2027, 1, 1), 2, repeat="months", monthly="last") == ["2027-01-31", "2027-02-28"]
    assert days((2027, 1, 8), (2027, 1, 1), 3, repeat="months", monthly="weekday") == [
        "2027-01-08", "2027-02-12", "2027-03-12"]
    assert days((2027, 1, 29), (2027, 1, 1), 3, repeat="months", monthly="weekday") == [
        "2027-01-29", "2027-02-26", "2027-03-26"]
    assert days((2028, 2, 29), (2028, 1, 1), 5, repeat="years") == [
        "2028-02-29", "2029-02-28", "2030-02-28", "2031-02-28", "2032-02-29"]


def test_hours_and_minutes(times):
    assert times((2027, 1, 1), (2027, 1, 2, 7), 3, repeat="hours", every=6) == [
        "2027-01-02 12:00", "2027-01-02 18:00", "2027-01-03 00:00"]
    assert times((2027, 1, 1), (2027, 1, 1, 18), 2, repeat="minutes", every=45) == [
        "2027-01-01 18:45", "2027-01-01 19:30"]
    assert times((2027, 1, 1), (2027, 1, 1), 9, repeat="hours", every=5, until=date(2027, 1, 1)) == [
        "2027-01-01 18:00", "2027-01-01 23:00"]


def test_every_schedule_moves_forward(plan):
    timing = plan.module("timing")
    for repeat in timing.REPEATS[1:]:
        for monthly in timing.MONTHLY:
            for start in (date(2024, 2, 29), date(2027, 1, 31)):
                schedule = timing.Plan(start, 2, 30, repeat, 7, (0, 6), monthly)
                found = timing.coming(schedule, BERLIN, at(2026, 12, 31), 30)
                assert len(found) == 30 and found == sorted(set(found)) and found[0] > at(2026, 12, 31)
                # Looking from any moment in between gives the same next time.
                assert timing.following(schedule, BERLIN, found[20] - 1) == found[20]


def test_descriptions(plan):
    timing = plan.module("timing")

    def words(**options):
        return timing.describe(timing.Plan(date(2027, 1, 8), 18, 0, **options))

    assert words() == "Once, on 8 January 2027 at 18:00"
    assert words(repeat="weeks", every=2, weekdays=(0, 4)) == "Every 2 weeks on Monday and Friday at 18:00"
    assert words(repeat="weeks", weekdays=tuple(range(7))) == "Every day at 18:00"
    assert words(repeat="months", monthly="weekday") == "Every month on the second Friday at 18:00"
    assert words(repeat="years", until=date(2030, 1, 1)) == "Every year on 8 January at 18:00, until 1 January 2030"
    assert words(repeat="minutes", every=30) == "Every 30 minutes"


# -------------------------------------------------------------------- posting

async def test_posts_once_at_its_time(plan):
    message = await plan.add()
    await plan.service.tick(message["next_at"] - 1)
    assert plan.posts == []
    await asyncio.gather(*(plan.service.tick(message["next_at"]) for _ in range(3)))
    assert [post.content for post in plan.posts] == ["Hello"]
    row = await plan.row(message)
    assert (row["enabled"], row["next_at"], row["times"], row["last_at"]) == (False, None, 1, message["next_at"])


async def test_repeats_and_posts_only_once_after_a_long_break(plan):
    message = await plan.add({"repeat": "hours"})
    due = message["next_at"]
    await plan.service.tick(due)
    await plan.service.tick(due + 5 * HOUR + 60)
    assert len(plan.posts) == 2
    assert (await plan.row(message))["next_at"] == due + 6 * HOUR


async def test_too_late_is_skipped(plan):
    once, daily = await plan.add(), await plan.add({"repeat": "days"})
    await plan.service.tick(once["next_at"] + 6 * HOUR + 1)
    assert plan.posts == []
    assert (await plan.shown(once))["status"] == "paused"   # Its time is still ahead of the real clock.
    assert "skipped" in (await plan.shown(once))["problem"]
    row = await plan.row(daily)
    assert row["enabled"] and row["next_at"] == daily["next_at"] + DAY and "skipped" in row["problem"]
    await plan.service.tick(row["next_at"])
    assert len(plan.posts) == 1 and (await plan.row(daily))["problem"] == ""


async def test_a_restart_costs_nothing_even_without_late_posts(plan):
    await plan.plugin.settings.set("late_hours", 0)
    message = await plan.add({"repeat": "days"})
    await plan.service.tick(message["next_at"] + 590)
    await plan.service.tick(message["next_at"] + DAY + 610)
    assert len(plan.posts) == 1


async def test_failures_are_retried_and_then_given_up(plan):
    message = await plan.add({"repeat": "days"})
    due = message["next_at"]
    plan.channel.send_error = fakes.forbidden()
    await plan.service.tick(due)
    shown = await plan.shown(message)
    assert shown["retrying"] and shown["next_at"] == due and "does not let" in shown["problem"]
    plan.channel.send_error = None
    await plan.service.tick(due + 60)
    assert plan.posts == []   # Not before five minutes have passed.
    await plan.service.tick(due + 301)
    assert len(plan.posts) == 1 and (await plan.row(message))["next_at"] == due + DAY

    plan.channel.send_error = fakes.forbidden()
    for day in (1, 2):
        for seconds in (0, 301, 6 * HOUR + 1):
            await plan.service.tick(due + day * DAY + seconds)
    row = await plan.row(message)
    assert row["next_at"] == due + 3 * DAY and row["problem"].count("skipped") == 1


async def test_fixing_a_message_posts_it_right_away(plan):
    message = await plan.add()
    plan.guild.channels.remove(plan.channel)
    await plan.service.tick(message["next_at"])
    assert "no longer exists" in (await plan.shown(message))["problem"]
    other = plan.guild.channel("other")
    fixed = {**message["spec"], "channel_id": str(other.id)}
    assert (await plan.call("POST", "/messages/save", {"id": str(message["id"]), "message": fixed}))[0] == 200
    await plan.service.tick(message["next_at"] + 1)
    assert [post.content for post in other.messages] == ["Hello"]


async def test_one_broken_message_does_not_stop_the_others(plan):
    broken = plan.guild.channel("broken")
    await plan.add(channel_id=str(broken.id))
    message = await plan.add()
    broken.send_error = RuntimeError("unexpected")
    await plan.service.tick(message["next_at"])
    assert len(plan.posts) == 1


async def test_mentions(plan):
    await plan.add(mention=str(plan.role.id), text="Hi @everyone {server} {members}")
    await plan.add(mention="everyone", silent=True)
    last = await plan.add(text="<@&1>", style="card", title="{weekday}", colour="#00FF00",
                          image="https://example.com/a.png")
    await plan.service.tick(last["next_at"])
    first, second, third = plan.posts
    assert first.content == f"<@&{plan.role.id}> Hi @everyone The {{date}} Tavern 1,284"
    assert [role.id for role in first.allowed_mentions.roles] == [plan.role.id] and not first.allowed_mentions.everyone
    assert second.content == "@everyone Hello" and second.allowed_mentions.everyone and second.silent
    assert third.content is None and not third.allowed_mentions.roles and not third.allowed_mentions.everyone
    assert third.embed.title.endswith("day") and third.embed.colour.value == 0x00FF00 and third.embed.image.url


async def test_replace_and_quiet(plan):
    replacing = await plan.add({"repeat": "days"}, replace=True)
    for day in range(3):
        await plan.service.tick(replacing["next_at"] + day * DAY)
    assert len(plan.posts) == 1
    await plan.command("delete", message=str(replacing["id"]))

    quiet = await plan.add({"repeat": "days"}, quiet=True)
    await plan.service.tick(quiet["next_at"])
    plan.channel.last_message_id = plan.posts[-1].id
    await plan.service.tick(quiet["next_at"] + DAY)
    assert len(plan.posts) == 2 and (await plan.row(quiet))["next_at"] == quiet["next_at"] + 2 * DAY
    plan.channel.last_message_id = 1
    await plan.service.tick(quiet["next_at"] + 2 * DAY)
    assert len(plan.posts) == 3


async def test_publishing(plan):
    message = await plan.add({"repeat": "days"}, publish=True)
    await plan.service.tick(message["next_at"])
    assert not plan.posts[0].published
    plan.channel._type = discord.ChannelType.news.value
    await plan.service.tick(message["next_at"] + DAY)
    assert plan.posts[1].published

    async def refuse(self):
        raise fakes.forbidden()

    publish, fakes.Message.publish = fakes.Message.publish, refuse
    try:
        await plan.service.tick(message["next_at"] + 2 * DAY)
    finally:
        fakes.Message.publish = publish
    assert len(plan.posts) == 3 and "not published" in (await plan.row(message))["problem"]


async def test_time_zone_moves_messages(plan):
    message = await plan.add()
    status, _ = await plan.call("PUT", "/settings", {"values": {"timezone": "Asia/Tokyo"}})
    assert status == 200
    expected = message["next_at"] - 9 * HOUR
    assert (await plan.shown(message))["next_at"] == expected
    await plan.service.tick()
    assert (await plan.row(message))["next_at"] == expected
    assert (await plan.call("PUT", "/settings", {"values": {"timezone": "Mars/Base"}}))[0] == 400
    # Doppler's own form does not check it.
    await plan.plugin.settings.set("timezone", "Mars/Base")
    await plan.service.tick(expected)
    assert plan.posts == [] and (await plan.call("GET", "/overview"))[1]["zone"] is None
    assert (await plan.call("POST", "/messages/save", {"message": plan.spec()}))[0] == 400


# ------------------------------------------------------------------ endpoints

async def test_editing(plan):
    message = await plan.add({"repeat": "days"}, text="A long first line that is cut off at some point, surely")
    assert message["spec"]["name"].endswith("…") and len(message["spec"]["name"]) <= 40
    key = {"id": str(message["id"])}

    _, skipped = await plan.call("POST", "/messages/skip", key)
    assert skipped["next_at"] == message["next_at"] + DAY
    # Changing the words keeps what was skipped; changing the schedule does not.
    _, saved = await plan.call("POST", "/messages/save", {**key, "message": {**message["spec"], "text": "New"}})
    assert saved["next_at"] == skipped["next_at"]

    assert (await plan.call("POST", "/messages/turn", {**key, "enabled": False}))[1]["next_at"] is None
    assert (await plan.shown(message))["status"] == "paused"
    assert (await plan.call("POST", "/messages/skip", key))[0] == 400
    await plan.service.tick(message["next_at"] + DAY)
    assert plan.posts == []
    assert (await plan.call("POST", "/messages/turn", {**key, "enabled": True}))[1]["next_at"] == message["next_at"]

    assert (await plan.call("POST", "/messages/post", key))[1] == {"channel": "news"}
    row = await plan.row(message)
    assert plan.posts[0].content == "New" and row["times"] == 0 and row["next_at"] == message["next_at"]
    assert (await plan.call("POST", "/messages/delete", key))[0] == 200
    for action in ("delete", "post", "skip"):
        assert (await plan.call("POST", f"/messages/{action}", key))[0] == 404


async def test_past_times(plan):
    past = {"start": "2021-01-01"}
    assert (await plan.call("POST", "/messages/save", {"message": plan.spec(past)}))[0] == 400
    message = await plan.add(past, enabled=False)
    assert (await plan.shown(message))["status"] == "finished"
    assert (await plan.call("POST", "/messages/turn", {"id": str(message["id"]), "enabled": True}))[0] == 400
    assert (await plan.add(past | {"repeat": "weeks"}))["next_at"] > time.time()
    ended = past | {"repeat": "days", "until": "2021-02-01"}
    assert (await plan.call("POST", "/messages/save", {"message": plan.spec(ended)}))[0] == 400


async def test_bad_input(plan):
    other = plan.guild.category("Info")
    bad_values = (
        {"text": " "}, {"text": 1}, {"text": "x" * 1901}, {"text": "\ud800"}, {"channel_id": "1"},
        {"channel_id": plan.channel.id}, {"channel_id": str(other.id)}, {"mention": "9"}, {"mention": None},
        {"mention": str(plan.guild.id)}, {"style": "x"}, {"style": []}, {"quiet": 1}, {"name": "x" * 81},
        {"style": "card", "colour": "red"}, {"style": "card", "image": "http://example.com/a.png"},
        {"style": "card", "title": "x" * 257}, {"schedule": None},
    )
    for values in bad_values:
        status, body = await plan.call("POST", "/messages/save", {"message": plan.spec() | values})
        assert status == 400 and body["message"], values
    for schedule in (
        {"start": "2027-02-30"}, {"start": "1999-01-01"}, {"start": None}, {"time": "24:00"}, {"time": "9:00"},
        {"repeat": "x"}, {"repeat": []}, {"repeat": "days", "every": 0}, {"repeat": "days", "every": True},
        {"repeat": "minutes", "every": 4}, {"repeat": "hours", "every": 2**70}, {"repeat": "weeks", "weekdays": [7]},
        {"repeat": "weeks", "weekdays": [True]}, {"repeat": "months", "monthly": "x"},
        {"repeat": "days", "until": "2020-01-01"}, {"repeat": "days", "until": 5},
    ):
        assert (await plan.call("POST", "/messages/save", {"message": plan.spec(schedule)}))[0] == 400, schedule
        assert (await plan.call("POST", "/preview", {"schedule": plan.spec(schedule)["schedule"]}))[0] == 400
    for body in ([], {"id": 1}, {"id": "²"}, {"id": "9" * 20}, {"id": "-1"}):
        assert (await plan.call("POST", "/messages/delete", body))[0] == 400
    assert (await plan.call("POST", "/messages/save", {"message": plan.spec(), "enabled": 1}))[0] == 400
    assert (await plan.call("POST", "/messages/save", data=b"{"))[0] == 400
    assert (await plan.call("POST", "/messages/save", data=b"x" * 70_000))[0] == 413
    assert await plan.store.all() == []


async def test_limit_holds_for_simultaneous_requests(plan):
    plan.module("service").MAX_MESSAGES = 3
    answers = await asyncio.gather(
        *(plan.call("POST", "/messages/save", {"message": plan.spec()}) for _ in range(6)))
    assert sorted(status for status, _ in answers) == [200] * 3 + [400] * 3
    assert len({body["id"] for status, body in answers if status == 200}) == 3


async def test_overview_options_and_preview(plan):
    message = await plan.add(mention=str(plan.role.id))
    plan.channel.deny(plan.guild.me, "mention_everyone", "embed_links")
    plan.role.mentionable = False
    shown = await plan.shown(message)
    assert shown["spec"]["channel_id"] == str(plan.channel.id) and "Nobody is notified" in shown["problem"]
    _, options = await plan.call("GET", "/options")
    assert options["channels"][0] | {"missing": ["Embed Links"], "news": False} == options["channels"][0]
    assert options["roles"] == [{"id": str(plan.role.id), "name": "Gamers", "mentionable": False}]
    _, preview = await plan.call("POST", "/preview", {"schedule": plan.spec({"repeat": "days"})["schedule"]})
    assert len(preview["times"]) == 5 and preview["summary"] == "Every day at 18:00"

    plan.bot.online.clear()
    assert (await plan.call("GET", "/overview"))[1]["connected"] is False
    assert (await plan.call("GET", "/options"))[0] == 503
    await plan.service.tick(message["next_at"])
    assert plan.posts == []


# ------------------------------------------------------- commands and loading

async def test_commands(plan):
    assert "Nothing is planned" in await plan.command("list")
    answer = await plan.command("add", channel=plan.channel, text="One\\nTwo", time="9:05", repeat="weeks",
                                notify=plan.role)
    assert answer.startswith("✅"), answer
    (message,) = await plan.store.all()
    assert message["spec"]["text"] == "One\nTwo" and message["spec"]["schedule"]["time"] == "09:05"
    assert 0 < message["next_at"] - time.time() <= DAY
    key = str(message["id"])
    cog = plan.bot.get_cog("ScheduleCog")
    choices = await cog._names(fakes.Interaction(plan.staff, plan.channel), "ONE")
    assert [choice.value for choice in choices] == [key]
    assert "One Two" in await plan.command("list")
    assert "Skipped" in await plan.command("skip", message=key)
    assert "paused" in await plan.command("pause", message=key)
    assert "next on" in await plan.command("resume", message=key)
    assert "#news" in await plan.command("post", message=key)
    assert "suggested" in await plan.command("post", message="something")
    options = {"channel": plan.channel, "text": "x"}
    assert "already passed" in await plan.command("add", time="18:00", date="2021-01-01", **options)
    assert "like 18:00" in await plan.command("add", time="6 pm", **options)
    assert "Deleted" in await plan.command("delete", message=key)


async def test_commands_respect_permissions(plan):
    member = fakes.Member(plan.guild, "Kim")
    for name, arguments in (("list", {}), ("delete", {"message": "1"}),
                            ("add", {"channel": plan.channel, "text": "x", "time": "18:00"})):
        assert "Manage Server" in await plan.command(name, member, **arguments)
    cog = plan.bot.get_cog("ScheduleCog")
    assert await cog._names(fakes.Interaction(member, plan.channel), "") == []

    plan.channel.deny(plan.staff, "mention_everyone")
    options = {"channel": plan.channel, "text": "x", "time": "18:00"}
    plan.guild.everyone.mentionable = False
    assert "cannot mention" in await plan.command("add", notify=plan.guild.everyone, **options)
    plan.channel.deny(plan.staff, "send_messages")
    assert "cannot write" in await plan.command("add", **options)
    assert await plan.store.all() == []


async def test_long_lists_fit_in_one_message(plan):
    for number in range(30):
        await plan.add(name=f"{number} " + "x" * 70)
    answer = await plan.command("list")
    assert len(answer) <= 2000 and "more on the dashboard" in answer


async def test_reload_keeps_everything(plan):
    message = await plan.add()
    for _ in range(2):
        assert await plan.doppler.registry.unload("scheduled")
        assert plan.bot.tree.get_commands() == [] and endpoints.declared() == []
        await plan.load()
    assert await plan.row(message) == message
    assert (await plan.call("GET", "/settings"))[1]["fields"][0]["key"] == "timezone"


async def test_the_clock_runs_by_itself(plan):
    message = await plan.add()
    await plan.store.change(message["id"], next_at=int(time.time()))
    plan.service.begin()
    async with asyncio.timeout(5):
        while not plan.posts:  # noqa: ASYNC110
            await asyncio.sleep(0.01)


async def test_untrusted_source(doppler, http):
    doppler.install(ROOT / "scheduled")
    doppler.set_trusted(False)
    plan = await Harness(doppler, http).load()
    assert endpoints.declared() == []
    assert (await plan.command("add", channel=plan.channel, text="x", time="18:00")).startswith("✅")
    (entry,) = await doppler.registry.describe()
    assert [setting["key"] for setting in entry["settings_schema"]] == [
        "timezone", "late_hours", "default_channel_id", "default_role_id"]


async def test_newer_database_is_left_alone(plan):
    await plan.plugin.ctx.db.execute("PRAGMA user_version = 99")
    await plan.doppler.registry.unload("scheduled")
    assert not await plan.doppler.registry.load("scheduled")
    assert endpoints.declared() == [] and plan.bot.tree.get_commands() == []
