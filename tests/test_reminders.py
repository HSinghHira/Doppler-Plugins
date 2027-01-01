"""Reminders: times as people write them, delivery, putting off, closed messages, channels and the page."""

import asyncio
import importlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
import fakes
import pytest
from conftest import ROOT
from discord import app_commands

from dopplerbot.plugins import endpoints

NOW = datetime(2027, 1, 1, 12, 30, tzinfo=UTC)       # A Friday.
BERLIN = ZoneInfo("Europe/Berlin")


class Member(fakes._Sends, fakes.Member):
    """Also takes direct messages."""

    def __init__(self, guild, name):
        super().__init__(guild, name)
        self.messages, self.send_error = [], None


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.general, self.knock = self.guild.channel("general"), self.guild.channel("reminders")
        self.a, self.b = Member(self.guild, "Robin"), Member(self.guild, "Kim")
        self.guild.members = [self.a, self.b]
        self.now = NOW

    plugin = property(lambda self: self.doppler.registry.loaded["reminders"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    def module(self, name):
        return importlib.import_module(type(self.plugin).__module__.rpartition(".")[0] + f".{name}")

    async def load(self):
        assert await self.doppler.registry.load("reminders"), self.doppler.registry.errors
        # Let the plugin see `now` instead of the real time.
        for name in ("service", "cog"):
            self.module(name).time = SimpleNamespace(time=lambda: self.now.timestamp())
        self.service._task.cancel()      # The tests look at the clock themselves.
        return self

    async def tick(self, **later):
        self.now += timedelta(**later)
        return await self.service.tick(self.now.timestamp())

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/reminders{path}", **options) as response:
            return response.status, await response.json()

    async def _answer(self, user, work, channel=None, message=None, data=None):
        interaction = fakes.Interaction(user, channel or self.general, message)
        interaction.type, interaction.data = discord.InteractionType.component, data
        interaction.shown = {}

        async def send(content=None, *, view=None, embed=None, **options):
            interaction.shown = {"view": view, "embed": embed}
            await interaction._send(content, view=view)
        interaction.edit_original_response = interaction.followup.send = send
        await work(interaction)
        return interaction

    async def command(self, name, user, channel=None, /, **arguments):
        cog = self.bot.get_cog("RemindersCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]

        async def work(interaction):
            try:
                await command.callback(cog, interaction, **arguments)
            except Exception as error:
                await cog.cog_app_command_error(interaction, error)
        return await self._answer(user, work, channel)

    async def remind(self, user=None, when="in 10 minutes", what="Call the dentist", **options):
        answer = await self.command("remind", user or self.a, when=when, what=what, **options)
        assert "✅" in answer.last, answer.last
        return answer.last

    async def press(self, user, message, label=None, custom_id=None):
        if custom_id is None:
            custom_id = next(item.custom_id for item in message.view.children if item.label == label)
        return await self._answer(user, self.bot.get_cog("RemindersCog").on_interaction, message.channel, message,
                                  {"custom_id": custom_id})


@pytest.fixture
async def plugin(doppler, http):
    doppler.install(ROOT / "reminders")
    return await Harness(doppler, http).load()


# ------------------------------------------------------------------------ times

@pytest.mark.parametrize(("text", "expected"), [
    ("20m", "2027-01-01 12:50"), ("in 2 hours", "2027-01-01 14:30"), ("1h30m", "2027-01-01 14:00"),
    ("in an hour and 5 minutes", "2027-01-01 13:35"), ("half an hour", "2027-01-01 13:00"),
    ("1.5 hours", "2027-01-01 14:00"), ("2 days", "2027-01-03 12:30"), ("in 2 days at 9:00", "2027-01-03 09:00"),
    ("in 1 month", "2027-02-01 12:30"), ("a week", "2027-01-08 12:30"), ("18:00", "2027-01-01 18:00"),
    ("9:00", "2027-01-02 09:00"), ("at 15", "2027-01-01 15:00"), ("6pm", "2027-01-01 18:00"),
    ("12am", "2027-01-02 00:00"), ("12:45 pm", "2027-01-01 12:45"), ("today 18:00", "2027-01-01 18:00"),
    ("tonight", "2027-01-01 20:00"), ("Tomorrow", "2027-01-02 09:00"), ("tomorrow, 9:15", "2027-01-02 09:15"),
    ("tomorrow evening", "2027-01-02 18:00"), ("in the evening", "2027-01-01 18:00"),
    ("day after tomorrow 8am", "2027-01-03 08:00"), ("friday 18:00", "2027-01-01 18:00"),
    ("friday 9:00", "2027-01-08 09:00"), ("next friday 18:00", "2027-01-08 18:00"), ("mon", "2027-01-04 09:00"),
    ("9:00 on monday", "2027-01-04 09:00"), ("next week", "2027-01-08 09:00"), ("24 dec", "2027-12-24 09:00"),
    ("dec 24th at 6pm", "2027-12-24 18:00"), ("1 jan 10:00", "2028-01-01 10:00"), ("1 january", "2028-01-01 09:00"),
    ("24. december 2028", "2028-12-24 09:00"), ("29 feb", "2028-02-29 09:00"), ("5 sept", "2027-09-05 09:00"),
    ("2027-12-31 18:00", "2027-12-31 18:00"), ("2027-12-31T18:00", "2027-12-31 18:00"),
    ("31.12.2027 18:00", "2027-12-31 18:00"), ("31.12. 18:00", "2027-12-31 18:00"),
])
async def test_understands_times(plugin, text, expected):
    moment, _ = plugin.module("when").parse(text, UTC, NOW.timestamp())
    assert f"{datetime.fromtimestamp(moment, UTC):%Y-%m-%d %H:%M}" == expected


@pytest.mark.parametrize(("text", "why"), [
    ("", "When"), ("soon", "understand"), ("10", "understand"), ("today", "what time"), ("today 9:00", "passed"),
    ("25:00", "time of day"), ("13pm", "1 to 12"), ("12/24", "slashes"), ("31 feb", "not exist"), ("0m", "right now"),
    ("2027-02-30", "not exist"), ("2020-01-01", "passed"), ("6 years", "5 years"), ("999999 years", "5 years"),
    ("2 hours at 9:00", "either"), ("1.5 months", "whole"), ("x" * 101, "understand"), ("18:00 19:00", "understand"),
    ("tomorrow maybe", "understand"), ("９:００", "understand"), ("-5m", "understand"), ("999999999m", "understand"),
])
async def test_explains_what_it_does_not_understand(plugin, text, why):
    with pytest.raises(plugin.module("errors").ReminderError, match=why):
        plugin.module("when").parse(text, UTC, NOW.timestamp())


async def test_times_follow_the_clock_when_it_changes(plugin):
    when = plugin.module("when")
    before = datetime(2027, 3, 27, 12, tzinfo=BERLIN)        # The clocks change that night.
    for text, hours in (("in 1 day", 23), ("tomorrow 12:00", 23), ("24 hours", 24)):
        moment, _ = when.parse(text, BERLIN, before.timestamp())
        assert moment - before.timestamp() == hours * 3600, text

    first = int(datetime(2027, 3, 26, 8, tzinfo=BERLIN).timestamp())
    at = first
    for _ in range(5):
        at = when.following(first, "day", BERLIN, at)
        assert datetime.fromtimestamp(at, BERLIN).hour == 8


async def test_repeats_keep_their_day(plugin):
    following = plugin.module("when").following

    def dates(start, repeat, count=4):
        first = int(datetime.fromisoformat(f"{start}T09:00+00:00").timestamp())
        found, at = [], first - 1
        for _ in range(count):
            at = following(first, repeat, UTC, at)
            found.append(f"{datetime.fromtimestamp(at, UTC):%m-%d}")
        return found

    assert dates("2027-01-31", "month") == ["01-31", "02-28", "03-31", "04-30"]
    assert dates("2027-01-01", "workday") == ["01-01", "01-04", "01-05", "01-06"]
    assert dates("2027-01-02", "workday", 1) == ["01-04"], "not at the weekend"
    assert dates("2027-01-01", "fortnight", 3) == ["01-01", "01-15", "01-29"]
    assert dates("2028-02-29", "year", 5) == ["02-29", "02-28", "02-28", "02-28", "02-29"]
    first = int(NOW.timestamp())
    assert following(first, "day", UTC, first + 400 * 86400 + 5) == first + 401 * 86400, "missed ones are left out"
    assert following(first, "", UTC, first) is None


# --------------------------------------------------------------------- delivery

async def test_sends_a_direct_message_once(plugin):
    answer = await plugin.remind()
    assert "in a direct message" in answer and "time zone" not in answer
    wait = await plugin.tick(minutes=9, seconds=50)
    assert plugin.a.messages == [] and wait == 10
    await plugin.tick(seconds=10)
    await plugin.tick(days=3)
    (message,) = plugin.a.messages
    assert message.embed.description == "Call the dentist"
    assert message.buttons == ["In 10 minutes", "In 1 hour", "Tomorrow", "Done"]
    assert message.view.is_finished(), "otherwise old code answers after a reload"
    assert "Note" not in [field.name for field in message.embed.fields]


async def test_the_clock_runs_by_itself(doppler, http):
    doppler.install(ROOT / "reminders")
    harness = Harness(doppler, http)
    assert await doppler.registry.load("reminders")
    await harness.remind(when="in 1 hour")
    await harness.store.change(1, next_at=1)
    harness.service._changed.set()
    for _ in range(200):
        if harness.a.messages:
            break
        await asyncio.sleep(0.01)
    assert len(harness.a.messages) == 1


async def test_repeats_and_skips_what_was_missed(plugin):
    await plugin.remind(when="18:00", repeat="day")
    await plugin.tick(hours=5, minutes=30)
    await plugin.tick(days=3, hours=2)
    first, late = plugin.a.messages
    assert first.buttons[-1] == "Stop repeating"
    assert "This was due" in late.embed.fields[0].value
    (waiting,) = await plugin.store.waiting()
    assert waiting["next_at"] == datetime(2027, 1, 5, 18, tzinfo=UTC).timestamp() and waiting["times"] == 2

    answer = await plugin.press(plugin.a, late, "Stop repeating")
    assert "no longer repeats" in answer.last
    await plugin.tick(days=5)
    assert len(plugin.a.messages) == 2


async def test_tries_again_when_discord_fails_and_gives_up_after_a_day(plugin):
    await plugin.remind()
    plugin.a.send_error = fakes.http_error(discord.DiscordServerError, 500)
    await plugin.tick(minutes=10)
    (waiting,) = await plugin.store.waiting()
    assert "tries again" in waiting["problem"]
    plugin.a.send_error = None
    await plugin.tick(minutes=4)
    assert plugin.a.messages == []
    await plugin.tick(minutes=1)
    assert len(plugin.a.messages) == 1 and await plugin.store.waiting() == []

    await plugin.remind()
    plugin.a.send_error = fakes.http_error(discord.DiscordServerError, 500)
    await plugin.tick(minutes=10)
    await plugin.tick(days=1)
    assert await plugin.store.waiting() == []
    assert "for a day" in (await plugin.command("reminders list", plugin.a)).last


async def test_a_repeating_one_keeps_its_times_while_discord_fails(plugin):
    await plugin.remind(when="18:00", repeat="day")
    plugin.a.send_error = fakes.http_error(discord.DiscordServerError, 500)
    await plugin.tick(hours=5, minutes=30)
    plugin.a.send_error = None
    await plugin.tick(minutes=5)
    (waiting,) = await plugin.store.waiting()
    assert len(plugin.a.messages) == 1
    assert waiting["next_at"] == datetime(2027, 1, 2, 18, tzinfo=UTC).timestamp() and waiting["snooze_at"] is None


async def test_closed_messages_go_to_the_channel_without_saying_what(plugin):
    await plugin.remind(what="Secret present")
    plugin.a.send_error = fakes.forbidden()
    await plugin.tick(minutes=10)
    assert "do not accept direct messages" in (await plugin.command("reminders list", plugin.a)).last
    _, overview = await plugin.call("GET", "/overview")
    assert "1 reminder could not be delivered" in overview["problems"][0]

    await plugin.plugin.settings.set("channel_id", plugin.knock.id)
    await plugin.remind(what="Secret present")
    await plugin.tick(minutes=10)
    (message,) = plugin.knock.messages
    assert "Secret" not in message.content and message.embed is None
    assert [who.id for who in message.allowed_mentions.users] == [plugin.a.id]

    answer = await plugin.press(plugin.b, message, "Show my reminder")
    assert "somebody else" in answer.last and answer.shown["embed"] is None
    answer = await plugin.press(plugin.a, message, "Show my reminder")
    assert answer.shown["embed"].description == "Secret present"


async def test_closed_messages_and_a_hidden_channel(plugin):
    await plugin.plugin.settings.set("channel_id", plugin.knock.id)
    plugin.knock.deny(plugin.a, "view_channel")
    await plugin.remind()
    plugin.a.send_error = fakes.forbidden()
    await plugin.tick(minutes=10)
    assert plugin.knock.messages == [] and len(await plugin.store.missed(plugin.a.id)) == 1


async def test_who_left_gets_nothing(plugin):
    await plugin.remind(repeat="day")
    plugin.guild.members.remove(plugin.a)
    _, overview = await plugin.call("GET", "/overview")
    assert overview["reminders"][0]["member"] is None
    await plugin.tick(minutes=10)
    assert plugin.a.messages == [] and await plugin.store.get(1) is None


async def test_old_ones_are_deleted(plugin):
    await plugin.remind()
    await plugin.tick(minutes=10)
    await plugin.tick(days=29)
    assert await plugin.store.get(1)
    await plugin.tick(days=2)
    assert await plugin.store.get(1) is None
    answer = await plugin.press(plugin.a, plugin.a.messages[0], "In 1 hour")
    assert "not exist any more" in answer.last


# --------------------------------------------------------------------- channels

async def test_reminds_in_a_channel(plugin):
    assert f"<#{plugin.general.id}>" in await plugin.remind(what="Raid @everyone", where="here")
    await plugin.tick(minutes=10)
    (message,) = plugin.general.messages
    assert message.content == f"🔔 {plugin.a.mention}" and "everyone" not in message.content
    assert message.allowed_mentions.everyone is False and message.allowed_mentions.roles is False
    answer = await plugin.press(plugin.b, message, "Done")
    assert "somebody else" in answer.last
    assert await plugin.store.get(1)


async def test_members_get_no_further_than_by_themselves(plugin):
    plugin.general.deny(plugin.a, "send_messages")
    answer = await plugin.command("remind", plugin.a, when="1h", what="x", where="here")
    assert "cannot write" in answer.last
    plugin.general.denied.clear()
    await plugin.remind(where="here")
    plugin.general.deny(plugin.a, "send_messages")      # Such as by a mute in the meantime.
    await plugin.tick(minutes=10)
    assert plugin.general.messages == []
    assert "cannot write" in plugin.a.messages[0].embed.fields[0].value

    plugin.general.denied.clear()
    await plugin.plugin.settings.set("public", False)
    answer = await plugin.command("remind", plugin.a, when="1h", what="x", where="here")
    assert "turned off" in answer.last
    plugin.general.deny(plugin.guild.me, "embed_links")
    await plugin.plugin.settings.set("public", True)
    answer = await plugin.command("remind", plugin.a, when="1h", what="x", where="here")
    assert "The bot needs Embed Links" in answer.last


async def test_a_deleted_channel_becomes_a_direct_message(plugin):
    await plugin.remind(where="here")
    plugin.guild.channels.remove(plugin.general)
    await plugin.tick(minutes=10)
    assert "does not let the bot post" in plugin.a.messages[0].embed.fields[0].value


async def test_moderation_filters_apply_in_channels(plugin):
    plugin.doppler.install(ROOT / "automod")
    assert await plugin.doppler.registry.load("automod"), plugin.doppler.registry.errors
    moderation = plugin.doppler.registry.loaded["automod"].instance
    await moderation.settings.set("banned_words", "badword")
    found = await moderation.checker.find("a badword here")
    assert found, "the filter itself objects"
    answer = await plugin.command("remind", plugin.a, when="1h", what="a badword here", where="here")
    assert "filters" in answer.last
    await plugin.remind(what="a badword here")
    await plugin.remind(what="fine", where="here")


# ------------------------------------------------------------- putting off, done

async def test_putting_off_and_done(plugin):
    await plugin.remind()
    await plugin.tick(minutes=10)
    first = plugin.a.messages[0]
    answer = await plugin.press(plugin.a, first, "In 1 hour")
    assert answer.shown["view"] is None and "again on" in answer.shown["embed"].fields[-1].value
    await asyncio.gather(*(plugin.press(plugin.a, first, "In 1 hour") for _ in range(3)))
    assert len(await plugin.store.waiting()) == 1, "pressing twice makes no second one"
    await plugin.press(plugin.a, first, "Done")
    assert len(await plugin.store.waiting()) == 1, "an old button does not delete what was put off"
    await plugin.tick(hours=1)
    assert len(plugin.a.messages) == 2

    await plugin.press(plugin.a, plugin.a.messages[1], "Tomorrow")
    (waiting,) = await plugin.store.waiting()
    assert waiting["snooze_at"] == (plugin.now + timedelta(days=1)).timestamp()
    await plugin.tick(days=1)
    answer = await plugin.press(plugin.a, plugin.a.messages[2], "Done")
    assert "Done" in answer.shown["embed"].fields[-1].value
    assert await plugin.store.get(1) is None


async def test_putting_off_a_repeating_one_keeps_its_times(plugin):
    await plugin.remind(when="18:00", repeat="day")
    await plugin.tick(hours=5, minutes=30)
    await plugin.press(plugin.a, plugin.a.messages[0], "In 1 hour")
    await plugin.tick(hours=1)
    assert len(plugin.a.messages) == 2
    (waiting,) = await plugin.store.waiting()
    assert waiting["next_at"] == datetime(2027, 1, 2, 18, tzinfo=UTC).timestamp()


async def test_odd_buttons_are_ignored(plugin):
    message = SimpleNamespace(channel=plugin.general, embeds=[])
    for custom_id in ("tickets:open:1", "reminders:snooze-999:1", "reminders:nope:1"):
        assert (await plugin.press(plugin.a, message, custom_id=custom_id)).answers == []


# --------------------------------------------------------------------- commands

async def test_time_zones(plugin):
    answer = await plugin.remind(when="18:00")
    assert "time zone UTC" in answer
    assert "does not exist" in (await plugin.command("reminders timezone", plugin.a, name="Nowhere")).last
    assert "does not exist" in (await plugin.command("reminders timezone", plugin.a, name="../etc")).last
    assert "13:30" in (await plugin.command("reminders timezone", plugin.a, name="Europe/Berlin")).last
    assert "time zone" not in await plugin.remind(when="18:00")
    first, second = await plugin.store.waiting()
    assert second["first_at"] - first["first_at"] == 3600 and first["zone"] == "Europe/Berlin"
    assert "UTC" in (await plugin.command("reminders timezone", plugin.a, name="server")).last

    cog = plugin.bot.get_cog("RemindersCog")
    interaction = fakes.Interaction(plugin.a, plugin.general)
    found = await cog._zones(interaction, "new york")
    assert [choice.value for choice in found] == ["America/New_York"] and "07:30" in found[0].name
    assert (await cog._zones(interaction, ""))[0].value == "server"
    assert len(await cog._zones(interaction, "")) == 25


async def test_suggestions_show_what_is_understood(plugin):
    cog, interaction = plugin.bot.get_cog("RemindersCog"), fakes.Interaction(plugin.a, plugin.general)
    (choice,) = await cog._whens(interaction, " friday 18:00 ")
    assert choice.name == "friday 18:00 → Fri 1 Jan 2027, 18:00" and choice.value == "friday 18:00"
    assert await cog._whens(interaction, "fri") and await cog._whens(interaction, "whenever") == []
    assert len(await cog._whens(interaction, "")) == 7
    await plugin.remind(what="Mine " + "x" * 500)
    (mine,) = await cog._mine(interaction, "MINE")
    assert mine.value == "1" and len(mine.name) <= 100
    assert await cog._mine(fakes.Interaction(plugin.b, plugin.general), "") == []


async def test_list_change_and_delete(plugin):
    assert "no reminders" in (await plugin.command("reminders list", plugin.a)).last
    await plugin.remind(what="**Bold** [link](https://x.example)")
    await plugin.remind(when="2h", what="Other", repeat="week")
    shown = (await plugin.command("reminders list", plugin.a)).last
    assert "\\*\\*Bold" in shown and "Every week" in shown and "no reminders" in (
        await plugin.command("reminders list", plugin.b)).last

    async def change(user=plugin.a, reminder="1", **values):
        return (await plugin.command("reminders change", user, reminder=reminder, **values)).last

    assert "what to change" in await change()
    assert "somebody else" in await change(plugin.b, when="1h")
    assert "suggested" in await change(reminder="one")
    assert "✅" in await change(when="3h", what="New")
    assert "✅" in await change(repeat="workday")
    changed = await plugin.store.get(1)
    assert changed["text"] == "New" and changed["repeat"] == "workday"
    assert changed["next_at"] == datetime(2027, 1, 1, 15, 30, tzinfo=UTC).timestamp()
    assert "✅" in await change(repeat="once")
    await plugin.tick(hours=3)
    assert "is over" in await change(what="Newer")
    assert "✅" in await change(when="1h")

    assert "not exist" in (await plugin.command("reminders delete", plugin.b, reminder="1")).last
    assert "Deleted: New" in (await plugin.command("reminders delete", plugin.a, reminder="1")).last
    assert "Nothing" in (await plugin.command("reminders clear", plugin.a, confirm=False)).last
    assert "Deleted 1 reminder." in (await plugin.command("reminders clear", plugin.a, confirm=True)).last


async def test_limits_hold_for_simultaneous_ones(plugin):
    await plugin.plugin.settings.set("most", 2)
    answers = await asyncio.gather(*(plugin.command("remind", plugin.a, when="1h", what="x") for _ in range(5)))
    assert sum("✅" in answer.last for answer in answers) == 2
    await plugin.remind(plugin.b)
    await plugin.plugin.settings.set("repeats", False)
    answer = await plugin.command("remind", plugin.b, when="1h", what="x", repeat="day")
    assert "turned off" in answer.last
    for text, why in (("  ", "Write what"), ("x" * 1001, "1000"), ("\ud800", "cannot be saved")):
        assert why in (await plugin.command("remind", plugin.b, when="1h", what=text)).last


async def test_long_lists_fit_into_a_message(plugin):
    await plugin.plugin.settings.set("most", 100)
    for _ in range(40):
        await plugin.remind(what="*" * 1000)
    shown = (await plugin.command("reminders list", plugin.a)).last
    assert len(shown) <= 2000 and "more." in shown


async def test_remind_about_a_message(plugin):
    message = SimpleNamespace(jump_url="https://discord.com/channels/1/2/3", clean_content="Look  at\nthis")
    cog = plugin.bot.get_cog("RemindersCog")
    interaction = fakes.Interaction(plugin.a, plugin.general)
    await cog.from_message(interaction, message)
    form = interaction.modal
    assert form.note.default == "Look at this"
    form.when._value, form.note._value = "nonsense", ""
    answer = await plugin._answer(plugin.a, _submit(form))
    assert "understand" in answer.last
    form.when._value = "1h"
    answer = await plugin._answer(plugin.a, _submit(form))
    assert "✅" in answer.last
    await plugin.tick(hours=1)
    assert plugin.a.messages[0].embed.fields[0].value == message.jump_url
    await plugin.doppler.registry.unload("reminders")
    assert form.is_finished()


def _submit(form):
    async def work(interaction):
        try:
            await form.on_submit(interaction)
        except Exception as error:
            await form.on_error(interaction, error)
    return work


# ------------------------------------------------------------------ page, loading

async def test_page_shows_private_ones_without_their_text(plugin):
    await plugin.remind(what="Secret")
    await plugin.remind(plugin.b, when="2h", what="Raid", where="here", repeat="week")
    status, body = await plugin.call("GET", "/overview")
    assert status == 200 and "Secret" not in json.dumps(body)
    assert body["counts"] == {"waiting": 2, "members": 2, "repeating": 1, "channels": 1}
    private, public = body["reminders"]
    assert private["direct"] and private["text"] is None and isinstance(private["member_id"], str)
    assert (public["text"], public["channel"], public["repeat"]) == ("Raid", "general", "Every week")
    for search, total in (("KIM", 1), (str(plugin.a.id), 1), ("nobody", 0)):
        assert (await plugin.call("GET", f"/overview?q={search}"))[1]["total"] == total
    for query in ("page=0", "page=x", "page=1234567", "page=%C2%B2", "q=" + "x" * 101):
        assert (await plugin.call("GET", f"/overview?{query}"))[0] == 400

    assert (await plugin.call("POST", "/reminders/delete", {"id": public["id"]}))[0] == 200
    assert (await plugin.call("POST", "/reminders/delete", {"id": public["id"]}))[0] == 404
    for bad in ({"id": 1}, {"id": True}, {}, {"id": "-1"}, {"id": "9" * 16}, []):
        assert (await plugin.call("POST", "/reminders/delete", bad))[0] == 400
    assert (await plugin.call("POST", "/reminders/delete", data=b"{"))[0] == 400
    assert (await plugin.call("POST", "/reminders/delete", data=b" " * 70000))[0] == 413


async def test_settings_on_the_page(plugin):
    status, body = await plugin.call("GET", "/settings")
    assert [field["key"] for field in body["fields"]] == ["timezone", "channel_id", "public", "repeats", "most"]
    assert (await plugin.call("PUT", "/settings", {"values": {"timezone": "Mars/Base"}}))[0] == 400
    assert (await plugin.call("PUT", "/settings", {"values": {"timezone": "Asia/Tokyo"}}))[0] == 200
    await plugin.plugin.settings.set("timezone", "Mars")
    await plugin.plugin.settings.set("channel_id", 5)
    _, body = await plugin.call("GET", "/overview")
    assert len(body["problems"]) == 2 and body["zone"] == "UTC"
    assert "UTC" in await plugin.remind(when="18:00")


async def test_not_connected_yet(plugin):
    plugin.bot.online.clear()
    assert await plugin.call("GET", "/overview") == (200, {"connected": False})


async def test_reloads_and_keeps_reminders(plugin):
    await plugin.remind()
    tree = plugin.bot.tree
    for _ in range(2):
        assert await plugin.doppler.registry.unload("reminders")
        assert tree.get_commands() == [] and endpoints.declared() == []
        assert tree.get_command("Remind me about this", type=discord.AppCommandType.message) is None
        assert not plugin.bot.extra_events.get("on_interaction")
        await plugin.load()
    await plugin.tick(minutes=10)
    assert len(plugin.a.messages) == 1
    await plugin.press(plugin.a, plugin.a.messages[0], "In 1 hour")
    assert len(await plugin.store.waiting()) == 1


async def test_a_taken_name_leaves_nothing_behind(doppler):
    @app_commands.command(name="remind", description="Another plugin's")
    async def other(interaction):
        pass

    doppler.bot.tree.add_command(other)
    doppler.install(ROOT / "reminders")
    assert not await doppler.registry.load("reminders")
    assert doppler.bot.tree.get_commands() == [other] and endpoints.declared() == []
    assert doppler.bot.tree.get_command("Remind me about this", type=discord.AppCommandType.message) is None
    assert not doppler.bot.extra_events.get("on_interaction")


async def test_works_untrusted(doppler, http):
    doppler.install(ROOT / "reminders")
    doppler.set_trusted(False)
    harness = await Harness(doppler, http).load()
    assert endpoints.declared() == []
    (entry,) = await doppler.registry.describe()
    assert len(entry["settings_schema"]) == 5
    await harness.remind()


async def test_refuses_a_newer_database(plugin):
    store = plugin.store
    await store.migrate()
    await store.db.execute("PRAGMA user_version = 99")
    with pytest.raises(RuntimeError, match="newer"):
        await store.migrate()
    await store.db.execute("PRAGMA user_version = 1")


async def test_commands_say_when_the_plugin_stops(plugin):
    plugin.service.stopping = True
    answer = await plugin.command("remind", plugin.a, when="1h", what="x")
    assert "restarting" in answer.last
    assert await plugin.bot.get_cog("RemindersCog")._mine(fakes.Interaction(plugin.a, plugin.general), "") == []
    plugin.service.stopping = False
