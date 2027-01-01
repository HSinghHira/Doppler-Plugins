"""Birthdays: dates, the message and the role of the day, members who leave, and the page."""

import asyncio
import importlib
import json
import sys
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT

MORNING = datetime(2027, 3, 14, 10, tzinfo=UTC)
DAY = timedelta(days=1)


class Member(fakes.Member):
    display_avatar = SimpleNamespace(url="https://cdn.example/face.png")

    def __init__(self, guild, name, **options):
        super().__init__(guild, name, **options)
        self.name = name.lower()

    async def remove_roles(self, role, *, reason):
        await asyncio.sleep(0)
        if self.role_error:
            raise self.role_error
        self.roles.remove(role)


class Harness:
    def __init__(self, doppler, http):
        self.doppler, self._http, self.guild, self.bot = doppler, http, doppler.guild, doppler.bot
        self.guild.name = "Home"
        self.guild.me.display_avatar = Member.display_avatar
        self.guild.me.roles = [self.guild.role("Doppler", position=5)]
        self.guild.me.guild_permissions = discord.Permissions(manage_roles=True)
        self.channel, self.role = self.guild.channel("birthdays"), self.guild.role("Birthday")
        self.a, self.b, self.staff = (Member(self.guild, n) for n in ("Ann_a", "Bo", "Sam"))
        self.staff.guild_permissions = discord.Permissions(manage_guild=True)
        self.guild.members = [self.a, self.b, self.staff]
        self.now = MORNING

    plugin = property(lambda self: self.doppler.registry.loaded["birthdays"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)
    messages = property(lambda self: self.channel.messages)

    def hold_clock(self):
        """Let the plugin see `now` instead of the real time."""
        module = sys.modules[type(self.service).__module__]
        module.time = SimpleNamespace(time=lambda: self.now.timestamp())

    def module(self, name):
        return importlib.import_module(type(self.plugin).__module__.rpartition(".")[0] + f".{name}")

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, value)

    async def tick(self, now=None):
        self.now = now or self.now
        await self.service.tick(self.now.timestamp())

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self._http.request(method, f"/birthdays{path}", **options) as response:
            return response.status, await response.json()

    async def overview(self, query=""):
        status, body = await self.call("GET", f"/overview{query}")
        assert status == 200, body
        return body

    async def command(self, name, user, **arguments):
        cog = self.bot.get_cog("BirthdaysCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(user, self.channel)
        embeds = []

        async def send(content=None, *, embed=None, **options):
            assert options["allowed_mentions"].to_dict() == {"parse": []}
            embeds.append(embed)
            interaction.answers.append(content or embed.description)

        interaction.followup = SimpleNamespace(send=send)
        interaction.response.send_message = send
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction.last


@pytest.fixture
async def party(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "birthdays")
    assert await doppler.registry.load("birthdays"), doppler.registry.errors
    harness.hold_clock()
    await asyncio.sleep(0.02)
    await harness.set(channel_id=harness.channel.id, role_id=harness.role.id)
    return harness


# --------------------------------------------------------------------- dates

def test_leap_days_and_the_next_celebration(party):
    calendar = party.module("calendar")
    today = date(2027, 3, 14)
    assert calendar.next_day(14, 3, today, "before") == today
    assert calendar.next_day(13, 3, today, "before") == date(2028, 3, 13)
    assert calendar.next_day(29, 2, date(2027, 1, 1), "before") == date(2027, 2, 28)
    assert calendar.next_day(29, 2, date(2027, 1, 1), "after") == date(2027, 3, 1)
    assert calendar.next_day(29, 2, date(2028, 1, 1), "before") == date(2028, 2, 29)
    # Celebrated not long ago, on the same day, and a year ago.
    assert calendar.next_day(20, 3, today, "before", today) == date(2028, 3, 20)
    assert calendar.next_day(14, 3, today, "before", today) == today
    assert calendar.next_day(14, 3, today, "before", date(2026, 3, 14)) == today


@pytest.mark.parametrize(("day", "month", "year"), [
    (31, 2, None), (30, 2, 2000), (29, 2, 1999), (0, 1, None), (1, 13, None), (True, 1, None), ("1", 1, None),
    (1.0, 1, None), (1, 1, 2020), (1, 1, 1850), (1, 1, 3000), (1, 1, 10**30), (1, 1, "2000"), (None, None, None),
])
async def test_dates_that_cannot_be(party, day, month, year):
    body = {"member_id": str(party.a.id), "day": day, "month": month, "year": year}
    assert (await party.call("POST", "/birthdays", body))[0] == 400
    assert await party.store.birthdays() == []


def test_age_limit_counts_whole_years(party):
    calendar, error = party.module("calendar"), party.module("errors").BirthdayError
    calendar.check(14, 3, 2014, date(2027, 3, 14))
    with pytest.raises(error):
        calendar.check(15, 3, 2014, date(2027, 3, 14))


# ------------------------------------------------------------------- the day

async def test_a_whole_birthday(party):
    await party.service.set(party.a, 14, 3, 2000)
    midnight = MORNING.replace(hour=0)
    await party.tick(midnight - timedelta(seconds=1))
    assert party.a.roles == [] and party.messages == []
    await party.tick(midnight)
    assert party.a.roles == [party.role] and party.messages == []
    await party.tick(midnight + timedelta(hours=9))
    await party.tick(midnight + timedelta(hours=9, seconds=20))
    (message,) = party.messages
    assert message.content == party.a.mention
    assert f"{party.a.mention} (turns 27)" in message.embed.description and message.embed.thumbnail.url
    assert message.allowed_mentions.to_dict() == {"parse": [], "users": [party.a.id]}
    await party.tick(midnight + DAY - timedelta(seconds=1))
    assert party.a.roles == [party.role]
    await party.tick(midnight + DAY)
    assert party.a.roles == [] and await party.store.given() == {} and len(party.messages) == 1
    await party.tick(datetime(2028, 3, 14, 10, tzinfo=UTC))
    assert party.a.roles == [party.role] and len(party.messages) == 2


async def test_time_zone_decides_when_the_day_begins(party):
    await party.set(timezone="America/New_York", time="00:00")
    await party.service.set(party.a, 14, 3)
    await party.tick(datetime(2027, 3, 14, 4, 59, tzinfo=UTC))
    assert party.messages == [] and party.a.roles == []
    await party.tick(datetime(2027, 3, 14, 5, 0, tzinfo=UTC))
    assert len(party.messages) == 1 and party.a.roles == [party.role]
    # The clocks change on this day, so it only has 23 hours.
    await party.tick(datetime(2027, 3, 15, 3, 59, tzinfo=UTC))
    assert party.a.roles == [party.role]
    await party.tick(datetime(2027, 3, 15, 4, 0, tzinfo=UTC))
    assert party.a.roles == []


async def test_everybody_in_one_message_and_latecomers(party):
    notify = party.guild.role("Party people")
    await party.set(style="text", message="{count} in {server}: {members} / {names}", notify_role_id=notify.id)
    for member in (party.a, party.b):
        await party.service.set(member, 14, 3)
    await asyncio.gather(party.tick(), party.tick())
    (message,) = party.messages
    assert message.content == (f"{notify.mention}\n2 in Home: {party.a.mention} and {party.b.mention} / "
                               "Ann\\_a and Bo")
    assert message.allowed_mentions.to_dict()["roles"] == [notify.id]
    # Entering it on the day works, without notifying the role once more.
    assert "That is today" in await party.command("birthday set", party.staff, day=14, month=3)
    await party.tick()
    assert party.messages[1].content == f"1 in Home: {party.staff.mention} / Sam"
    assert "roles" not in party.messages[1].allowed_mentions.to_dict()


async def test_nobody_is_celebrated_twice(party):
    await party.service.set(party.a, 14, 3)
    await party.tick()
    await party.command("birthday remove", party.a)
    await party.tick()
    assert party.a.roles == []
    answer = await party.command("birthday set", party.a, day=14, month=3)
    await party.command("birthday remove", party.a)
    assert "That is today" in answer  # Still the same day, so the same party.
    assert "celebrated not long ago, so the next time is in 2028" in \
        await party.command("birthday set", party.a, day=15, month=3)
    await party.tick(MORNING + DAY)
    assert party.a.roles == [] and len(party.messages) == 1
    # Staff may correct a mistake.
    await party.command("birthday-admin set", party.staff, member=party.a, day=16, month=3)
    await party.tick(MORNING + 2 * DAY)
    assert party.a.roles == [party.role] and len(party.messages) == 2


async def test_names_cannot_do_harm(party):
    party.a.display_name = "{server} [x](https://evil.example) @everyone **"
    await party.set(style="text", message="{names}", ping=False)
    await party.service.set(party.a, 14, 3)
    await party.tick()
    text = party.messages[0].content
    assert "Home" not in text and "https://" not in text and "@everyone" not in text and "\\*\\*" in text
    assert party.messages[0].allowed_mentions.to_dict() == {"parse": []}


async def test_long_days_are_split(party):
    crowd = [Member(party.guild, f"Member {number}") for number in range(95)]
    party.guild.members += crowd
    for member in crowd:
        await party.service.set(member, 14, 3, 2000)
    for style in ("card", "text"):
        await party.set(style=style, message="{members}" + "!" * 1200)
        party.messages.clear()
        for member in crowd:
            await party.store.set_party(member.id, None)
        await party.tick()
        for message in party.messages:
            assert len(message.content) <= 2000 and len(message.allowed_mentions.users) <= 40
        text = "".join(message.content for message in party.messages)
        assert all(member.mention in text for member in crowd)


async def test_a_message_discord_refuses_is_tried_again(party):
    await party.service.set(party.a, 14, 3)
    party.channel.send_error = fakes.http_error(discord.HTTPException, 500)
    await party.tick()
    assert any("did not take the birthday message" in text for text in (await party.overview())["problems"])
    party.channel.send_error = None
    await party.tick(MORNING + timedelta(minutes=5))
    assert party.messages == []
    await party.tick(MORNING + timedelta(minutes=10))
    assert len(party.messages) == 1 and (await party.overview())["problems"] == []


# --------------------------------------------------------------------- roles

async def test_only_roles_from_the_bot_are_taken(party):
    party.a.roles = [party.role]
    for member in (party.a, party.b):
        await party.service.set(member, 14, 3)
    await party.tick()
    party.b.roles.clear()  # Staff took it away.
    await party.tick()
    assert party.b.roles == []
    await party.tick(MORNING + DAY)
    assert party.a.roles == [party.role]


async def test_another_role_during_the_day(party):
    other = party.guild.role("Cake")
    await party.service.set(party.a, 14, 3)
    await party.tick()
    await party.set(role_id=other.id)
    await party.tick()
    assert party.a.roles == [other]
    await party.set(role_id=0)
    await party.tick()
    assert party.a.roles == []


async def test_a_role_that_cannot_be_taken_yet(party):
    await party.service.set(party.a, 14, 3)
    await party.tick()
    party.role.position = 9
    await party.tick(MORNING + DAY)
    assert party.a.roles == [party.role]
    assert any("above @Birthday" in text for text in (await party.overview())["problems"])
    party.role.position = 1
    party.a.role_error = fakes.forbidden()
    await party.tick()
    assert any("did not let the bot change" in text for text in (await party.overview())["problems"])
    party.a.role_error = None
    await party.tick(party.now + timedelta(minutes=5))
    assert party.a.roles == [party.role]
    await party.tick(party.now + timedelta(minutes=5))
    assert party.a.roles == [] and (await party.overview())["problems"] == []


@pytest.mark.parametrize(("change", "said"), [
    (lambda p: setattr(p.role, "_permissions", discord.Permissions(kick_members=True).value), "Kick Members"),
    (lambda p: setattr(p.role, "managed", True), "managed by Discord"),
    (lambda p: setattr(p.guild.me, "guild_permissions", discord.Permissions()), "Manage Roles"),
    (lambda p: p.guild.roles.remove(p.role), "no longer exists"),
])
async def test_roles_that_are_never_given(party, change, said):
    await party.service.set(party.a, 14, 3)
    change(party)
    await party.tick()
    assert party.a.roles == [] and any(said in text for text in (await party.overview())["problems"])
    assert len(party.messages) == 1  # The message does not depend on it.


async def test_verifier_comes_first(party):
    party.doppler.registry.manifests["verifier"] = None
    verified = party.guild.role("Verified")
    try:
        for member in (party.a, party.b):
            await party.service.set(member, 14, 3)
        await party.tick()
        overview = await party.overview()
        assert party.messages == [] and party.a.roles == [] and overview["paused"] and not overview["celebrating"]
        assert "Verifier is installed" in overview["problems"][0]
        await party.set(who="role", need_role_id=verified.id)
        party.a.roles = [verified]
        await party.tick()
        assert party.a.roles == [verified, party.role] and party.b.roles == []
        assert party.b.mention not in party.messages[0].content
        assert "Bo" not in await party.command("birthday next", party.a)
    finally:
        del party.doppler.registry.manifests["verifier"]


# ------------------------------------------------------------ people who leave

async def test_birthdays_of_people_who_left(party):
    for member in (party.a, party.b):
        await party.service.set(member, 1, 6)
    party.guild.members.remove(party.a)
    await party.tick(MORNING + DAY)
    assert [entry["name"] for entry in (await party.overview())["birthdays"]] == [None, "Bo"]
    await party.tick(MORNING + 20 * DAY)
    party.guild.members.append(party.a)
    await party.tick(MORNING + 21 * DAY)
    party.guild.members.remove(party.a)
    await party.tick(MORNING + 35 * DAY)  # Coming back began the 30 days anew.
    assert len(await party.store.birthdays()) == 2
    party.guild.chunked = False
    await party.tick(MORNING + 70 * DAY)  # Who is there is not known.
    assert len(await party.store.birthdays()) == 2
    party.guild.chunked = True
    await party.tick(MORNING + 71 * DAY)
    assert [entry.user_id for entry in await party.store.birthdays()] == [party.b.id]


async def test_leaving_on_the_day(party):
    await party.service.set(party.a, 14, 3)
    await party.tick()
    party.guild.members.remove(party.a)
    await party.tick(MORNING + DAY)
    assert await party.store.given() == {}


# ------------------------------------------------------------------ commands

async def test_member_commands(party):
    assert "have not entered" in await party.command("birthday show", party.a)
    saved = await party.command("birthday set", party.a, day=1, month=6, year=2000)
    assert "1 June 2000" in saved and "how old you turn" in saved
    assert "**1 June 2000** and turn 27 in 2027" in await party.command("birthday show", party.a)
    other = await party.command("birthday show", party.b, member=party.a)
    assert "Ann\\_a** has their birthday on **1 June** and turns 27" in other
    await party.set(ages=False)
    other = await party.command("birthday show", party.b, member=party.a)
    assert "27" not in other.replace("2027", "") and "2000" not in other
    assert "**1 June** · Ann\\_a · <t:" in await party.command("birthday next", party.b)
    assert "does not exist" in await party.command("birthday set", party.a, day=31, month=2)
    assert "deleted" in await party.command("birthday remove", party.a)
    assert "No birthday is saved" in await party.command("birthday remove", party.a)


async def test_staff_commands(party):
    for name, arguments in (("set", {"member": party.a, "day": 1, "month": 1}), ("remove", {"member": party.a}),
                            ("test", {}), ("status", {})):
        assert "Manage Server" in await party.command(f"birthday-admin {name}", party.a, **arguments)
    assert "1 January" in await party.command("birthday-admin set", party.staff, member=party.a, day=1, month=1)
    assert "#birthdays at 09:00 (UTC)" in await party.command("birthday-admin status", party.staff)
    assert "deleted" in await party.command("birthday-admin remove", party.staff, member=party.a)
    assert "Nobody was notified" in await party.command("birthday-admin test", party.staff)
    assert party.messages[0].allowed_mentions.to_dict() == {"parse": []}


# ------------------------------------------------------------------ the page

async def test_page(party):
    status, saved = await party.call(
        "POST", "/birthdays", {"member_id": str(party.a.id), "day": 29, "month": 2, "year": 2004})
    assert status == 200 and saved == {"name": "Ann_a", "date": "29 February 2004"}
    await party.service.set(party.b, 14, 3)
    await party.tick()
    body = await party.overview()
    json.dumps(body, allow_nan=False)
    assert body["celebrating"][0] | {"told": True, "has_role": True} == body["celebrating"][0]
    assert [(entry["name"], entry["in_days"], entry["on"]) for entry in body["birthdays"]] == [
        ("Bo", 0, "2027-03-14"), ("Ann_a", 352, "2028-02-29")]
    assert body["birthdays"][1]["id"] == str(party.a.id) and body["birthdays"][1]["turns"] == 24
    found = await party.overview("?q=ANN")
    assert found["total"] == 1 and found["saved"] == 2
    assert (await party.overview("?page=2"))["birthdays"] == []
    _, members = await party.call("GET", "/members?q=b")
    assert members == {"members": [{"id": str(party.b.id), "name": "Bo", "username": "bo"}]}
    assert await party.call("POST", "/test") == (200, {"channel": "birthdays"})
    assert (await party.call("POST", "/birthdays/remove", {"member_id": str(party.a.id)}))[0] == 200
    assert (await party.call("POST", "/birthdays/remove", {"member_id": str(party.a.id)}))[0] == 404


async def test_page_refuses_bad_input(party):
    for member_id in (None, 5, True, "", "x", "-1", "0", "9" * 19, "1" * 30):
        assert (await party.call("POST", "/birthdays/remove", {"member_id": member_id}))[0] == 400
    assert (await party.call("POST", "/birthdays", {"member_id": "5", "day": 1, "month": 1}))[0] == 404
    for path in ("/overview?page=0", "/overview?page=x", "/overview?page=9999999", f"/overview?q={'x' * 101}"):
        assert (await party.call("GET", path))[0] == 400
    for data in (b"{", b"[]", b'"' + b"x" * 70_000 + b'"'):
        assert (await party.call("POST", "/birthdays", data=data))[0] in (400, 413)


async def test_offline_and_bad_time_zone(party):
    await party.set(timezone="Mars/Base")
    await party.service.set(party.a, 14, 3)
    await party.tick()
    assert party.messages == [] and "time zone" in (await party.overview())["problems"][0]
    party.bot.online.clear()
    assert await party.overview() == {"connected": False}
    assert (await party.call("GET", "/members?q=a"))[0] == 503
    assert "still connecting" in await party.command("birthday set", party.a, day=1, month=1)
    party.bot.online.set()


# ----------------------------------------------------------------- lifecycle

async def test_reload_keeps_everything(party):
    await party.service.set(party.a, 14, 3)
    await party.tick()
    old = party.service
    assert await party.doppler.registry.reload("birthdays"), party.doppler.registry.errors
    party.hold_clock()
    await party.tick()
    assert len(party.messages) == 1 and party.a.roles == [party.role]
    with pytest.raises(Exception, match="restarting"):
        await old.busy(old.tick())
    await party.tick(MORNING + DAY)
    assert party.a.roles == []


async def test_works_without_trust(doppler, http):
    doppler.set_trusted(False)
    doppler.install(ROOT / "birthdays")
    assert await doppler.registry.load("birthdays"), doppler.registry.errors
    assert {command.name for command in doppler.bot.tree.get_commands()} == {"birthday", "birthday-admin"}
    assert (await http.get("/birthdays/overview")).status == 404


async def test_failed_upgrade_changes_nothing(party, monkeypatch):
    module = party.module("store")
    await party.service.set(party.a, 14, 3)
    monkeypatch.setattr(module, "MIGRATIONS", (*module.MIGRATIONS, "DELETE FROM birthdays; SELECT broken;"))
    with pytest.raises(Exception, match="broken"):
        await party.store.migrate()
    assert len(await party.store.birthdays()) == 1
    assert await party.store.db.fetchone("PRAGMA user_version") == (1,)
