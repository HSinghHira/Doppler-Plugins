import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
import fakes
import pytest
from conftest import ROOT

from statsbot import chart, clock, png, text

ANSWERS = json.loads((ROOT / "tests" / "fixtures" / "statsbot.json").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 16, 15, 30)    # A Wednesday.
TODAY = NOW.toordinal()


class Member(fakes.Member):
    voice = None

    def __init__(self, guild, name, **options):
        options.setdefault("joined_days", 400)
        super().__init__(guild, name, **options)
        self.name = name.lower()
        self.taken = []

    async def remove_roles(self, role, *, reason):
        if self.role_error:
            raise self.role_error
        self.roles.remove(role)
        self.taken.append(role)


class Voice(discord.VoiceChannel):
    category = None
    category_id = None
    permissions_for = fakes.TextChannel.permissions_for
    deny = fakes.TextChannel.deny
    members = ()

    def __init__(self, guild, name, *members):
        self.guild, self.id, self.name, self.denied = guild, fakes.next_id(), name, {}
        self.members = list(members)


class Interaction(fakes.Interaction):
    sent = None

    async def _send(self, content=None, **options):
        self.sent = options
        await super()._send(content, **options)


class Harness:
    """Drives StatsBot through the messages, commands and endpoints people use, at a time of our choice."""

    def __init__(self, doppler, http):
        self.doppler, self._http = doppler, http
        self.bot, self.guild, self.registry = doppler.bot, doppler.guild, doppler.registry
        guild = self.guild
        guild.name, guild.afk_channel, guild.stage_channels = "The Den", None, []
        self.chat, self.news, self.board = (guild.channel(name) for name in ("chat", "news", "reports"))
        self.lounge = Voice(guild, "Lounge")
        guild.channels.append(self.lounge)
        guild.voice_channels = [self.lounge]
        self.active, self.quiet = guild.role("Active"), guild.role("Quiet")
        guild.me.roles = [guild.role("Doppler", position=9)]
        guild.me.guild_permissions = discord.Permissions(manage_roles=True)
        guild.me.bot = True
        self.robin, self.kim = Member(guild, "Robin"), Member(guild, "Kim")
        self.admin = Member(guild, "Sam", manage_guild=True)
        guild.members = [guild.me, self.robin, self.kim, self.admin]
        self.time = NOW

    plugin = property(lambda self: self.registry.loaded["statsbot"].instance)
    service = property(lambda self: self.plugin.service)
    store = property(lambda self: self.service.store)

    async def load(self, since=TODAY - 400):
        """Loaded, as if it had been counting since that day. Ticks only come from the test."""
        assert await self.registry.load("statsbot"), self.registry.errors
        self.service._task.cancel()
        self.service.now = lambda: self.time.replace(tzinfo=self.service.config.zone)
        self.service.started = since
        self.service._roles_at = 1e12   # Roles are only looked at when a test asks for it.
        await self.store.set_note("started", str(since))
        return self

    async def set(self, **values):
        for key, value in values.items():
            await self.plugin.settings.set(key, getattr(value, "id", value))
        await self.service.refresh()

    async def event(self, name, *arguments):
        for listener in self.bot.extra_events.get(f"on_{name}", []):
            await listener(*arguments)

    async def write(self, member, channel=None, times=1, **options):
        for _ in range(times):
            await self.event("message", SimpleNamespace(**{
                "author": member, "guild": self.guild, "channel": channel or self.chat, "webhook_id": None,
                "type": discord.MessageType.default, **options,
            }))

    async def past(self, member, days_ago, messages=0, voice=0, channel=None, hour=12):
        day, channel = TODAY - days_ago, channel or self.chat
        await self.store.add_daily({(day, channel.id, member.id): [messages, voice]})
        await self.store.add_hourly({(day, hour, channel.id): [messages, voice]})

    def talk(self, *members):
        for member in members:
            member.voice = SimpleNamespace(self_deaf=False, deaf=False)
        self.lounge.members = list(members)

    def minute(self, seconds=60):
        """Look at who is in voice, as if that much time had passed."""
        if self.service._sampled is None:
            self.service._sample_voice()
        self.service._sampled -= seconds
        self.service._sample_voice()

    async def numbers(self, member, days=1):
        await self.service.flush()
        return (await self.store.people(TODAY - days + 1, TODAY)).get(member.id, (0, 0))

    async def sync(self):
        self.service.roles.begin()
        if self.service.roles._task:
            await self.service.roles._task

    async def call(self, method, path, body=None, status=200):
        options = {} if body is None else {"json": body}
        async with self._http.request(method, f"/statsbot{path}", **options) as response:
            answer = await response.json()
            assert response.status == status, answer
            return answer

    async def command(self, name, user, where=None, **arguments):
        cog = self.bot.get_cog("StatsBotCog")
        command = {c.qualified_name: c for c in cog.walk_app_commands()}[name]
        interaction = Interaction(user, where or self.chat)
        arguments = {
            key: SimpleNamespace(value=value) if type(value) in (str, int) and key != "page" else value
            for key, value in arguments.items()
        }
        try:
            for check in command.checks:
                if "cooldown" not in check.__qualname__:
                    await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        return interaction


def shown(interaction) -> str:
    """Everything an embed says."""
    embed = interaction.sent["embed"]
    return "\n".join([embed.title, embed.description or "", *(f"{f.name}\n{f.value}" for f in embed.fields),
                      embed.footer.text or ""])


@pytest.fixture
async def stats(doppler, http, monkeypatch):
    monkeypatch.setattr(discord.Role, "is_bot_managed", lambda role: False)
    harness = Harness(doppler, http)
    doppler.install(ROOT / "statsbot")
    return await harness.load()


# ------------------------------------------------------------------ counting


async def test_messages_are_counted_by_day_hour_channel_and_member(stats):
    thread = fakes.Thread(stats.chat, "talk", discord.ChannelType.public_thread, True)
    await stats.write(stats.robin, times=2)
    await stats.write(stats.robin, thread)
    await stats.write(stats.kim, stats.news, type=discord.MessageType.reply)
    await stats.service.flush()
    assert await stats.store.places(TODAY, TODAY) == {stats.chat.id: (3, 0, 1), stats.news.id: (1, 0, 1)}
    assert await stats.store.by_hour(TODAY, TODAY) == [(2, 15, 4, 0)]
    assert await stats.numbers(stats.robin) == (3, 0)


async def test_what_is_not_a_message_of_a_member(stats):
    await stats.write(stats.guild.me)
    await stats.write(stats.robin, webhook_id=5)
    await stats.write(stats.robin, guild=None)
    await stats.write(stats.robin, type=discord.MessageType.new_member)
    await stats.write(SimpleNamespace(bot=False, id=1))     # Has left meanwhile.
    await stats.service.flush()
    assert await stats.store.places(0, TODAY) == {}


async def test_voice_time(stats):
    stats.talk(stats.robin, stats.kim)
    stats.minute()
    stats.minute()
    assert await stats.numbers(stats.robin) == (0, 120)
    stats.talk(stats.robin)                     # Alone.
    stats.minute()
    stats.talk(stats.robin, stats.guild.me)     # With a bot.
    stats.minute()
    stats.talk(stats.robin, stats.kim)          # With somebody who hears nothing.
    stats.kim.voice.self_deaf = True
    stats.minute()
    assert await stats.numbers(stats.robin) == (0, 120)
    await stats.set(count_deafened=True)
    stats.minute()
    assert await stats.numbers(stats.robin) == await stats.numbers(stats.kim) == (0, 180)
    await stats.set(count_alone=True)
    stats.talk(stats.robin)
    stats.minute()
    assert await stats.numbers(stats.robin) == (0, 240)
    stats.guild.afk_channel = stats.lounge
    stats.minute()
    assert await stats.numbers(stats.robin) == (0, 240)


async def test_voice_time_is_not_made_up_after_a_break(stats):
    stats.talk(stats.robin, stats.kim)
    stats.minute(seconds=5000)
    assert await stats.numbers(stats.robin) == (0, 120)
    stats.bot.online.clear()
    stats.service._sample_voice()
    stats.bot.online.set()
    stats.service._sample_voice()
    assert await stats.numbers(stats.robin) == (0, 120)


async def test_time_zone_decides_the_day(stats):
    stats.service.now = type(stats.service).now.__get__(stats.service)
    await stats.set(timezone="Asia/Kolkata")
    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    await stats.write(stats.robin)
    await stats.service.flush()
    (row,) = await stats.store.by_hour(0, now.toordinal() + 1)
    assert row[1] in (now.hour, (now.hour + 1) % 24)
    await stats.set(timezone="Nowhere/Land")
    assert "UTC" in (await stats.call("GET", "/status"))["problems"][0]


async def test_left_out_channels_categories_threads_and_roles(stats):
    category = stats.guild.category("Games")
    stats.news.category_id = category.id
    for kind, item in (("channel", stats.chat), ("channel", category), ("role", stats.quiet)):
        await stats.call("POST", "/excluded", {"kind": kind, "id": str(item.id)})
    thread = fakes.Thread(stats.chat, "talk", discord.ChannelType.public_thread, True)
    for channel in (stats.chat, thread, stats.news):
        await stats.write(stats.robin, channel)
    stats.kim.roles.append(stats.quiet)
    await stats.write(stats.kim, stats.board)
    stats.talk(stats.robin, stats.kim)
    stats.minute()
    assert await stats.numbers(stats.kim) == (0, 0)
    assert await stats.numbers(stats.robin) == (0, 60), "was not alone, even if the other one does not count"

    assert await stats.registry.reload("statsbot")
    listed = (await stats.call("GET", "/excluded"))["excluded"]
    assert {row["name"] for row in listed} == {"chat", "Games", "Quiet"}
    for row in listed:
        await stats.call("POST", "/excluded/delete", {"id": row["id"]})
    assert stats.service.excluded == {}


async def test_nothing_is_lost_when_the_database_fails_or_the_plugin_stops(stats, monkeypatch):
    await stats.write(stats.robin)

    async def broken(numbers):
        await stats.write(stats.robin)      # Another one arrives in the meantime.
        raise OSError("disk full")
    with monkeypatch.context() as patch:
        patch.setattr(stats.store, "add_daily", broken)
        with pytest.raises(OSError):
            await stats.service.flush()
    assert await stats.numbers(stats.robin) == (2, 0)
    assert await stats.store.totals(TODAY, TODAY) == (2, 0)

    await stats.write(stats.robin)
    assert await stats.registry.unload("statsbot")
    await stats.load()
    assert await stats.numbers(stats.robin) == (3, 0)


async def test_joins_leaves_and_members_each_day(stats):
    new = Member(stats.guild, "Nova")
    stats.guild.members.append(new)
    await stats.event("member_join", new)
    await stats.event("member_remove", stats.kim)
    await stats.event("member_join", stats.guild.me)
    await stats.service.tick()
    assert await stats.store.growth(TODAY, TODAY) == {TODAY: (1, 1, 4)}


async def test_old_numbers_are_deleted(stats):
    for days_ago in (91, 90, 1):
        await stats.past(stats.robin, days_ago, 1)
    await stats.set(keep_days="0")
    await stats.service.tick()
    assert len(await stats.store.by_day(0, TODAY)) == 3
    await stats.call("PUT", "/settings", {"values": {"keep_days": "90"}})
    await stats.service.tick()
    assert sorted(await stats.store.by_day(0, TODAY)) == [TODAY - 90, TODAY - 1]
    assert stats.service.first_day == TODAY - 90


# ---------------------------------------------------------------- statistics


async def test_overview(stats):
    await stats.past(stats.robin, 0, 5, 3600)
    await stats.past(stats.kim, 2, 3, channel=stats.news, hour=20)
    await stats.past(stats.robin, 7, 2, hour=10)
    await stats.past(stats.robin, 7, 50, hour=18)   # Later than now, a week ago.
    found = await stats.call("GET", "/overview?days=7")
    totals = found["totals"]
    assert (totals["messages"], totals["voice"], totals["active"], totals["members"]) == (8, 3600, 2, 3)
    assert totals["before"] == {"messages": 2, "voice": 0}, "compared up to the same hour"
    assert [bar["messages"] for bar in found["series"]] == [0, 0, 0, 0, 3, 0, 5]
    assert found["series"][-1]["from"] == found["series"][-1]["to"] == "2026-12-16"
    assert found["week"]["messages"][2][12] == 5 and found["week"]["messages"][0][20] == 3
    assert [row["name"] for row in found["channels"]["messages"]] == ["chat", "news"]
    assert found["members"]["voice"] == [{"id": str(stats.robin.id), "name": "Robin", "value": 3600}]

    found = await stats.call("GET", "/overview?days=91")
    assert len(found["series"]) == 13 and found["series"][-1]["from"] == "2026-12-10"
    assert found["series"][-1]["messages"] == 8 and found["series"][-2]["messages"] == 52


async def test_days_before_the_first_one_are_not_shown_as_zero(stats):
    stats.service.started = TODAY - 2
    await stats.past(stats.robin, 1, 4)
    found = await stats.call("GET", "/overview?days=28")
    assert [bar["messages"] for bar in found["series"]] == [0, 4, 0]
    assert found["totals"]["before"] is None


async def test_lists_of_channels_and_members(stats):
    gone = fakes.TextChannel(stats.guild, "gone")
    await stats.past(stats.robin, 0, 5)
    await stats.past(stats.robin, 0, 1, channel=gone)
    await stats.past(stats.kim, 3, 2, 7200, channel=stats.lounge)
    await stats.past(Member(stats.guild, "Left"), 0, 99)
    channels = (await stats.call("GET", "/channels?days=7"))["channels"]
    assert [row["name"] for row in channels] == ["chat", "Lounge", "news", "reports", "Deleted channels (1)"]
    assert channels[0]["people"] == 2 and channels[2]["last"] is None and channels[-1]["id"] is None
    assert (await stats.call("GET", "/channels?days=7&sort=voice"))["channels"][0]["name"] == "Lounge"
    members = (await stats.call("GET", "/members?days=7"))["members"]
    assert [(row["rank"], row["name"]) for row in members] == [(1, "Robin"), (2, "Kim")]
    found = (await stats.call("GET", "/members?days=7&q=SAM"))["members"]
    assert [(row["rank"], row["name"]) for row in found] == [(None, "Sam")]

    member = await stats.call("GET", f"/member?days=7&id={stats.kim.id}")
    assert member["ranks"] == {"messages": 2, "voice": 1} and member["last"] == "2026-12-13"
    channel = await stats.call("GET", f"/channel?days=7&id={stats.chat.id}")
    assert channel["people"] == 2 and [row["name"] for row in channel["members"]["messages"]] == ["Robin"]


async def test_quiet_members(stats):
    new = Member(stats.guild, "Nova", joined_days=0)
    new.joined_at = discord.utils.utcnow()
    stats.guild.members.append(new)
    for member in (stats.robin, stats.kim, stats.admin):
        member.joined_at = datetime(2026, 1, 1, tzinfo=ZoneInfo("UTC"))
    await stats.past(stats.robin, 29, 1)
    await stats.past(stats.kim, 30, 1)
    found = await stats.call("GET", "/quiet?days=30")
    assert [(row["name"], row["last"]) for row in found["members"]] == [("Sam", None), ("Kim", "2026-11-16")]
    stats.service.started = TODAY - 10
    assert (await stats.call("GET", "/quiet?days=30"))["missing_days"] == 20
    assert "20 days" in (await stats.command("stats-admin quiet", stats.admin)).last


# ------------------------------------------------------------------- privacy


async def test_members_can_take_their_name_off(stats):
    await stats.past(stats.robin, 1, 4, 60)
    await stats.past(stats.kim, 1, 1)
    await stats.write(stats.robin, times=2)     # Not written to the database yet.
    answer = await stats.command("stats privacy", stats.robin, choice="hide")
    assert "taken off" in answer.last
    await stats.write(stats.robin)
    assert await stats.numbers(stats.robin, 30) == (0, 0)
    assert (await stats.store.by_day(0, TODAY)) == {TODAY - 1: (5, 60), TODAY: (3, 0)}
    dump = json.dumps([await stats.store.db.fetchall(f"SELECT * FROM {t}") for t in ("daily", "hourly", "given")])
    assert str(stats.robin.id) not in dump
    overview = await stats.call("GET", "/overview?days=7")
    assert overview["totals"]["active"] == 1 and overview["totals"]["messages"] == 8
    assert (await stats.call("GET", "/channels?days=7"))["channels"][0]["people"] == 1
    assert "does not want" in (await stats.command("stats member", stats.kim, member=stats.robin)).last
    await stats.call("GET", f"/member?id={stats.robin.id}", status=400)
    assert (await stats.call("GET", "/excluded"))["excluded"] == [], "it is nobody else's business"
    await stats.call("POST", "/excluded/delete", {"id": str(stats.robin.id)}, 404)

    await stats.command("stats privacy", stats.robin, choice="show")
    await stats.write(stats.robin)
    assert await stats.numbers(stats.robin) == (1, 0)


async def test_deleting_one_member_or_everything(stats):
    await stats.past(stats.robin, 1, 4)
    await stats.call("POST", "/member/forget", {"id": str(stats.robin.id)})
    assert await stats.numbers(stats.robin, 30) == (0, 0)
    assert await stats.store.totals(0, TODAY) == (4, 0)
    await stats.call("POST", "/reset", {}, 400)
    await stats.write(stats.kim)
    await stats.call("POST", "/reset", {"confirm": True})
    await stats.service.flush()
    assert await stats.store.totals(0, TODAY) == (0, 0) and stats.service.started == TODAY


# --------------------------------------------------------------------- roles


async def rule(stats, role, kind, amount=0, days=30, status=200):
    body = {"id": str(role.id), "kind": kind, "amount": amount, "days": days}
    answer = await stats.call("POST", "/roles", body, status)
    if stats.service.roles._task:
        await stats.service.roles._task
    return answer


async def test_role_for_being_active_comes_and_goes(stats):
    await stats.past(stats.robin, 29, 10)
    await stats.past(stats.kim, 30, 10)
    await rule(stats, stats.active, "messages", 10)
    assert stats.active in stats.robin.roles and stats.active not in stats.kim.roles
    assert (await stats.call("GET", "/roles"))["rules"][0]["members"] == 1
    stats.time = NOW.replace(day=17)
    await stats.sync()
    assert stats.robin.taken == [stats.active]
    assert await stats.store.given(stats.active.id) == set()


async def test_role_for_voice_time(stats):
    await stats.past(stats.robin, 1, voice=3600)
    await stats.past(stats.kim, 1, voice=3599)
    await rule(stats, stats.active, "voice", 60)
    assert stats.active in stats.robin.roles and stats.active not in stats.kim.roles


async def test_role_for_being_quiet(stats):
    for member in stats.guild.members:
        member.joined_at = datetime(2026, 1, 1, tzinfo=ZoneInfo("UTC"))
    await stats.past(stats.robin, 1, 1)
    stats.service.started = TODAY - 29
    await rule(stats, stats.quiet, "quiet")
    assert stats.quiet not in stats.kim.roles, "nobody can know yet"
    assert (await stats.call("GET", "/roles"))["rules"][0]["starts"] == "2026-12-17"
    stats.service.started = TODAY - 30
    await stats.sync()
    assert stats.quiet in stats.kim.roles and stats.quiet not in stats.robin.roles + stats.guild.me.roles
    await stats.write(stats.kim)
    await stats.sync()
    assert stats.quiet not in stats.kim.roles


async def test_staff_decide_over_activity_roles(stats):
    await stats.past(stats.robin, 1, 10)
    await rule(stats, stats.active, "messages", 10)
    stats.robin.roles.remove(stats.active)
    stats.kim.roles.append(stats.active)
    await stats.sync()
    assert stats.active not in stats.robin.roles, "staff took it away"
    assert stats.active in stats.kim.roles, "staff gave it"
    await stats.call("POST", "/roles/delete", {"id": str(stats.active.id)})
    await stats.sync()
    assert stats.active in stats.kim.roles and stats.service.roles.rules == {}


async def test_next_to_verifier(stats):
    await stats.past(stats.robin, 1, 10)
    await stats.past(stats.kim, 1, 10)
    stats.registry.manifests["verifier"] = SimpleNamespace(id="verifier")
    try:
        await rule(stats, stats.active, "messages", 10)
        assert stats.active not in stats.robin.roles
        assert "Verifier is installed" in (await stats.call("GET", "/status"))["problems"][0]
        verified = stats.guild.role("Verified")
        stats.robin.roles.append(verified)
        await stats.set(need_role_id=verified)
        await stats.sync()
        assert stats.active in stats.robin.roles and stats.active not in stats.kim.roles
        assert (await stats.call("GET", "/status"))["problems"] == []
        await rule(stats, verified, "messages", 1, status=400)
    finally:
        del stats.registry.manifests["verifier"]


async def test_roles_that_cannot_be_given(stats):
    strong = stats.guild.role("Mods", permissions=discord.Permissions(ban_members=True).value)
    managed, high = stats.guild.role("Booster"), stats.guild.role("High", position=20)
    managed.managed = True
    for role in (strong, managed, stats.guild.everyone):
        assert "cannot be given" in (await rule(stats, role, "messages", 1, status=400))["message"]
    await stats.past(stats.robin, 1, 10)
    answer = await rule(stats, high, "messages", 1)
    assert "Move the bot's own role" in answer["rules"][0]["problem"] and high not in stats.robin.roles
    offered = {role["name"] for role in answer["roles"]}
    assert "Active" in offered and not offered & {"Mods", "Booster", "@everyone"}


async def test_discord_refuses_a_role(stats):
    await stats.past(stats.robin, 1, 10)
    stats.robin.role_error = fakes.forbidden()
    await rule(stats, stats.active, "messages", 1)
    assert "code 50013" in (await stats.call("GET", "/status"))["problems"][0]
    stats.robin.role_error = None
    await stats.sync()
    assert stats.active in stats.robin.roles and (await stats.call("GET", "/status"))["problems"] == []


# -------------------------------------------------------------------- report


@pytest.mark.parametrize("mode, now, due, first, last", [
    ("weekly", datetime(2026, 12, 14, 8, 59), "2026-12-07", "2026-11-30", "2026-12-06"),
    ("weekly", datetime(2026, 12, 14, 9), "2026-12-14", "2026-12-07", "2026-12-13"),
    ("monthly", datetime(2027, 1, 1, 8), "2026-12-01", "2026-11-01", "2026-11-30"),
    ("monthly", datetime(2027, 1, 1, 9), "2027-01-01", "2026-12-01", "2026-12-31"),
])
def test_when_reports_are_due(mode, now, due, first, last):
    day = clock.report_due(mode, 9, now)
    assert day.isoformat() == due
    assert tuple(map(clock.iso, clock.report_period(mode, day))) == (first, last)


async def test_report_comes_once_a_week(stats):
    await stats.set(report="weekly", report_channel_id=stats.board)
    await stats.past(stats.robin, 1, 4, 3600)
    await stats.past(stats.kim, 9, 2)
    await stats.service.tick()
    assert stats.board.messages == [], "not for the week before it was turned on"
    stats.time = datetime(2026, 12, 21, 8, 59)
    await stats.service.tick()
    assert stats.board.messages == []
    stats.time = datetime(2026, 12, 21, 9)
    await stats.service.tick()
    await stats.service.tick()
    (message,) = stats.board.messages
    fields = {field.name: field.value for field in message.embed.fields}
    assert message.embed.description == "14 December to 20 December 2026"
    assert fields["Messages"] == "**4**\n+100%" and fields["Active members"] == "**1**"
    assert "Robin" in fields["Top members by messages"] and fields["Busiest hour"] == "Tuesday, 12:00"
    assert png.size(message.file.fp.read()) == (chart.WIDTH, chart.HEIGHT)
    assert message.allowed_mentions.to_dict() == {"parse": []}

    await stats.set(report="off")
    await stats.service.tick()
    await stats.set(report="weekly")
    await stats.service.tick()
    assert len(stats.board.messages) == 1


async def test_report_leaves_out_hidden_channels_and_names(stats):
    stats.news.deny(stats.guild.everyone, "view_channel")
    await stats.past(stats.robin, 5, 9, channel=stats.news)
    await stats.past(stats.robin, 5, 4)
    await stats.set(report="weekly", report_channel_id=stats.board, report_members=False)
    assert (await stats.call("POST", "/report", {}))["channel"] == "reports"
    said = str(stats.board.messages[0].embed.to_dict())
    assert str(stats.chat.id) in said and str(stats.news.id) not in said and "Robin" not in said


async def test_report_problems(stats):
    assert "Choose a weekly" in (await stats.call("POST", "/report", {}, 400))["message"]
    await stats.set(report="weekly")
    assert "Choose a text channel" in (await stats.call("GET", "/status"))["problems"][0]
    await stats.set(report_channel_id=stats.board)
    stats.board.deny(stats.guild.me, "attach_files")
    assert "Attach Files" in (await stats.command("stats-admin report", stats.admin)).last
    stats.board.denied.clear()
    stats.board.send_error = fakes.forbidden()
    await stats.call("POST", "/report", {}, 502)
    stats.board.send_error = None
    stats.service.started = TODAY
    assert "no numbers" in (await stats.call("POST", "/report", {}, 400))["message"]


# ------------------------------------------------------------------ commands


async def test_server_command_hides_channels_others_cannot_see(stats):
    stats.news.deny(stats.guild.everyone, "view_channel")
    await stats.past(stats.robin, 1, 9, channel=stats.news)
    await stats.past(stats.robin, 1, 4, 5400)
    answer = await stats.command("stats server", stats.robin)
    said = shown(answer)
    assert "**13**" in said and f"<#{stats.chat.id}>" in said and f"<#{stats.news.id}>" not in said
    assert "1 h 30 min" in said and answer.sent["ephemeral"] is False and answer.sent["file"]
    assert f"<#{stats.news.id}>" in shown(await stats.command("stats server", stats.robin, stats.news))
    await stats.set(public=False)
    answer = await stats.command("stats server", stats.robin)
    assert f"<#{stats.news.id}>" in shown(answer) and answer.sent["ephemeral"] is True


async def test_member_channel_and_top_commands(stats):
    await stats.past(stats.robin, 1, 4, 60)
    await stats.past(stats.kim, 1, 5)
    said = shown(await stats.command("stats member", stats.robin, period=7))
    assert "**4**\n#2 on the server" in said and "**1 day**" in said
    said = shown(await stats.command("stats channel", stats.robin, channel=stats.chat))
    assert "**9**" in said and "**1.** Kim · 5 messages" in said
    said = shown(await stats.command("stats top", stats.robin, of="members"))
    assert said.index("🥇 Kim") < said.index("🥈 Robin") and "Page 1 of 1" in said
    said = shown(await stats.command("stats top", stats.robin, of="channels", by="voice", page=7))
    assert f"🥇 <#{stats.chat.id}> · 1 min" in said
    stats.news.deny(stats.robin, "view_channel")
    assert "cannot see" in (await stats.command("stats channel", stats.robin, channel=stats.news)).last
    stats.news.denied.clear()
    stats.news.deny(stats.guild.everyone, "view_channel")
    assert (await stats.command("stats channel", stats.robin, channel=stats.news)).sent["ephemeral"] is True
    assert "Bots" in (await stats.command("stats member", stats.robin, member=stats.guild.me)).last


async def test_staff_commands(stats):
    for name in ("status", "quiet", "report"):
        assert "Manage Server" in (await stats.command(f"stats-admin {name}", stats.robin)).last
    assert "**Time zone:** UTC" in (await stats.command("stats-admin status", stats.admin)).last
    assert "were not in voice" in (await stats.command("stats-admin quiet", stats.admin)).last


# ------------------------------------------------------------ page and start


@pytest.mark.parametrize("method, path, body, status", [
    ("GET", "/overview?days=5", None, 400), ("GET", "/overview?days=x", None, 400),
    ("GET", "/channels?sort=name", None, 400), ("GET", "/channels?page=0", None, 400),
    ("GET", "/members?q=" + "x" * 101, None, 400), ("GET", "/quiet?days=28", None, 400),
    ("GET", "/channel", None, 400), ("GET", "/channel?id=123", None, 404), ("GET", "/member?id=123", None, 404),
    ("POST", "/member/forget", {"id": 5}, 400), ("POST", "/roles", {"kind": "nope"}, 400),
    ("POST", "/roles", {"id": "5", "kind": "messages", "amount": True, "days": 30}, 400),
    ("POST", "/roles", {"id": "5", "kind": "messages", "amount": 5, "days": 91}, 400),
    ("POST", "/roles", {"id": "5", "kind": "quiet", "days": 30}, 404), ("POST", "/roles/delete", {"id": "5"}, 404),
    ("POST", "/excluded", {"kind": "member", "id": "5"}, 400), ("POST", "/excluded", {"kind": "role", "id": "5"}, 404),
    ("POST", "/excluded", [], 400), ("PUT", "/settings", {"values": {"timezone": "Nope"}}, 400),
    ("PUT", "/settings", {"values": {"report_hour": 24}}, 400),
])
async def test_bad_requests(stats, method, path, body, status):
    assert (await stats.call(method, path, body, status))["message"]


async def test_not_connected_yet(stats):
    stats.bot.online.clear()
    status = await stats.call("GET", "/status")
    assert status["connected"] is False
    for path in ("/overview", "/channels", "/members", "/quiet"):
        await stats.call("GET", path, status=503)
    for path in ("/roles", "/excluded", "/settings"):
        assert (await stats.call("GET", path))["connected"] is False
    await stats.service.tick()


async def test_works_without_trust_and_after_reloads(stats):
    await stats.write(stats.robin)
    for trusted in (False, True):
        stats.doppler.set_trusted(trusted)
        assert await stats.registry.reload("statsbot")
        names = sorted(command.name for command in stats.bot.tree.get_commands())
        assert names == ["stats", "stats-admin"]
        assert len(stats.bot.extra_events["on_message"]) == 1
        tasks = [task for task in asyncio.all_tasks() if task.get_name() == "statsbot"]
        assert len(tasks) == 1
    assert await stats.store.totals(0, TODAY * 2) == (1, 0)


async def test_auto_setup_with_verifier(stats):
    setup = stats.plugin.auto_setup
    verified = stats.guild.role("Verified")
    plan = await setup.plan()
    assert [row["key"] for row in plan["rows"]] == ["channel", "place"]
    stats.registry.manifests["verifier"] = SimpleNamespace(id="verifier")
    try:
        plan = await setup.plan({"channel": str(stats.board.id)})
        assert {row["key"]: row["value"] for row in plan["rows"]}["wait"] == str(verified.id)
        await setup.start({"channel": str(stats.board.id)}, plan["plan"])
        await setup.task
        assert setup.progress["error"] is None
    finally:
        del stats.registry.manifests["verifier"]
    values = await stats.plugin.settings.all()
    assert (values["report"], values["report_channel_id"], values["need_role_id"]) == \
        ("weekly", stats.board.id, verified.id)


async def test_fixture_matches_the_real_answers(stats):
    """The preview only shows what works if its sample answers look like the real ones."""
    await stats.past(stats.robin, 1, 4, 60)
    await rule(stats, stats.active, "messages", 1)
    await stats.call("POST", "/excluded", {"kind": "role", "id": str(stats.quiet.id)})

    def same(real, sample, where):
        if isinstance(real, dict) and isinstance(sample, dict):
            assert set(real) == set(sample), where
            for key in real:
                same(real[key], sample[key], f"{where}.{key}")
        elif isinstance(real, list) and real and sample:
            same(real[0], sample[0], f"{where}[]")

    for path in ("/status", "/overview", "/channels", "/members", "/quiet", "/roles", "/excluded", "/settings",
                 f"/channel?id={stats.chat.id}", f"/member?id={stats.robin.id}"):
        same(await stats.call("GET", path), ANSWERS["endpoints"][f"GET {path.partition('?')[0]}"], path)


# ------------------------------------------------------------- text and chart


def test_words():
    assert [text.duration(seconds) for seconds in (59, 3599, 3600, 5400, 360_000)] == \
        ["0 min", "59 min", "1 h", "1 h 30 min", "100 h"]
    assert [text.change(now, 10) for now in (15, 5, 10)] == ["+50%", "-50%", "±0%"]
    assert text.change(5, None) == text.change(5, 0) == ""
    assert "@everyone" not in text.plain("@everyone") and "<#1>" not in text.plain("<#1>")
    assert clock.zone("") is clock.zone("utc") and clock.zone("../etc") is None


def test_chart_draws_any_number_of_bars():
    for number in (1, 7, 31):
        bars = [{"from": f"2026-12-{day + 1:02}", "messages": day * 10, "voice": 0} for day in range(number)]
        assert png.size(chart.render(bars)) == (chart.WIDTH, chart.HEIGHT)
    assert [chart.nice_top(value) for value in (0, 1, 7, 99, 101, 0.3)] == [2, 1, 8, 100, 200, pytest.approx(0.4)]
    assert [chart.short(value) for value in (0, 2.5, 1000, 20_000, 1_500_000)] == ["0", "2.5", "1,000", "20K", "1.5M"]


@pytest.mark.parametrize("name", ["png.py", "font.py"])
def test_shared_files_match_welcome(name):
    assert (ROOT / "statsbot" / name).read_bytes() == (ROOT / "welcome" / name).read_bytes()
