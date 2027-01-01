"""Server Guard's raid mode: noticing a rush, pausing invites, slow mode, putting it back, and removing who joined."""

import asyncio
import time
from datetime import timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
import test_serverguard as base
from conftest import ROOT


class Harness(base.Harness):
    def __init__(self, doppler, http):
        super().__init__(doppler, http)
        guild = self.guild
        self.paused_until, self.features_paused, self.guild_error, self.slow_error = None, False, None, set()
        self.slowed, self.kicked, self.bulk, self.refuse = [], [], [], set()
        type(guild).invites_paused_until = property(lambda guild: self.paused_until)
        guild.invites_paused = lambda: self.features_paused or bool(
            self.paused_until and self.paused_until > discord.utils.utcnow())
        guild.edit, guild.kick, guild.bulk_ban = self.edit, self.kick, self.bulk_ban
        rights = guild.me.guild_permissions
        rights.update(manage_guild=True, kick_members=True)
        for channel in guild.channels:
            channel.slowmode_delay = 0
            channel.edit = self.editor(channel)
        self.memes.slowmode_delay = 3

    raid = property(lambda self: self.service.raid)

    def editor(self, channel):
        async def edit(*, slowmode_delay, reason):
            await asyncio.sleep(0)
            if channel in self.slow_error:
                raise fakes.forbidden()
            self.slowed.append((channel.name, slowmode_delay))
            channel.slowmode_delay = slowmode_delay
        return edit

    async def edit(self, *, invites_disabled_until, reason):
        if self.guild_error:
            raise self.guild_error
        assert invites_disabled_until is None or invites_disabled_until - discord.utils.utcnow() < timedelta(hours=24)
        self.paused_until = invites_disabled_until

    async def kick(self, member, *, reason):
        if member.id in self.refuse:
            raise fakes.forbidden()
        self.kicked.append(member.id)
        await self.leave(member)

    async def bulk_ban(self, users, *, reason, delete_message_seconds):
        users = list(users)
        assert 0 < len(users) <= 200
        self.bulk.append(len(users))
        banned = [user for user in users if user.id not in self.refuse]
        for user in banned:
            self.bans.add(user.id)
            await self.leave(user)
        return SimpleNamespace(banned=banned, failed=[])

    async def leave(self, member):
        self.guild.members.remove(member)
        await self.event("raw_member_remove", SimpleNamespace(guild_id=self.guild.id, user=member))

    async def join(self, count, start=0, **options):
        members = [base.Member(self.guild, f"Raider{number}", **options) for number in range(start, start + count)]
        for member in members:
            await self.event("member_join", member)
        await self.done()
        return members

    async def done(self):
        """Until nothing is left to do in the background."""
        for _ in range(3):
            if tasks := [task for task in self.raid._tasks if "again" not in repr(task)]:
                await asyncio.gather(*tasks)
            await asyncio.sleep(0.005)

    async def button(self, action, user, rest=None):
        interaction = fakes.Interaction(user, self.alerts)
        number = (await self.store.raids(1))[0]["id"]
        interaction.type = discord.InteractionType.component
        interaction.data = {"custom_id": f"serverguard:{action}:{rest or number}"}
        await self.event("interaction", interaction)
        await self.done()
        return interaction

    async def status(self):
        return (await self.raid.overview())["raids"][0]


@pytest.fixture
async def guard(doppler, http, monkeypatch):
    monkeypatch.setattr(fakes.Guild, "invites_paused_until", None, raising=False)
    harness = Harness(doppler, http)
    doppler.install(ROOT / "serverguard")
    assert await doppler.registry.load("serverguard"), doppler.registry.errors
    await harness.set(log_channel_id=harness.alerts.id, trap_channel_id=harness.trap.id, raid_joins=5)
    harness.raid.settle = 0.001
    yield harness
    await harness.done()


async def test_rush_turns_it_on_and_everything_is_put_back(guard):
    await guard.set(alert_role_id=guard.fan.id)
    await guard.join(4)
    assert not guard.alerts.messages
    await guard.join(1, 4)
    assert guard.paused_until > discord.utils.utcnow() + timedelta(minutes=29)
    assert sorted(guard.slowed) == [("general", 10), ("memes", 10)], "not the trap or the channel for alerts"
    (alert,) = guard.alerts.messages
    assert "5 members joined" in alert.embed.description and alert.content == guard.fan.mention
    assert alert.buttons == ["End raid mode", "Remove who joined"]
    await guard.join(3, 5)
    assert len(guard.alerts.messages) == 1 and "8 members joined" in alert.embed.description

    assert "Manage Server" in (await guard.button("raid-off", guard.robin)).last
    assert "over" in (await guard.button("raid-off", guard.sam)).last
    assert guard.paused_until is None and (guard.general.slowmode_delay, guard.memes.slowmode_delay) == (0, 3)
    assert not (await guard.status())["unrestored"] and alert.buttons == ["Remove who joined"]
    # Those who joined before do not start it again.
    await guard.join(1, 20)
    assert guard.raid.current is None


async def test_everybody_joining_at_once_starts_one_raid(guard):
    members = [base.Member(guard.guild, f"R{number}") for number in range(30)]
    await asyncio.gather(*(guard.event("member_join", member) for member in members))
    await guard.done()
    assert len(await guard.store.raids(9)) == 1 and (await guard.status())["joined"] == 30
    assert len(guard.alerts.messages) == 1


async def test_bots_slow_joins_and_off_do_not_start_it(guard, monkeypatch):
    await guard.join(8, bot=True)
    await guard.join(4, 10)
    now = time.monotonic()
    with monkeypatch.context() as patch:
        patch.setattr("time.monotonic", lambda: now + 61)
        await guard.event("member_join", base.Member(guard.guild, "Late"))
    await guard.set(raid_start="off")
    await guard.join(9, 30)
    assert await guard.store.raids(1) == []


async def test_only_an_alert_with_a_button(guard):
    await guard.set(raid_start="alert")
    await guard.join(6)
    assert guard.paused_until is None and not guard.slowed
    (alert,) = guard.alerts.messages
    assert alert.buttons == ["Turn raid mode on", "Remove who joined"]
    assert "is on until" in (await guard.button("raid-on", guard.sam)).last
    assert guard.paused_until and guard.slowed and alert.buttons[0] == "End raid mode"
    assert (await guard.status())["joined"] == 6


async def test_ends_by_itself_also_after_a_restart(guard, monkeypatch):
    await guard.join(5)
    assert await guard.doppler.registry.reload("serverguard")
    assert guard.raid.current["state"] == "on"
    await guard.doppler.registry.unload("serverguard")
    now = time.time()
    monkeypatch.setattr("time.time", lambda: now + 1801)
    assert await guard.doppler.registry.load("serverguard")
    await asyncio.sleep(0.05)
    await guard.done()
    raid = await guard.status()
    assert raid["state"] == "over" and raid["ended_by"] == "" and not raid["unrestored"]
    assert (guard.general.slowmode_delay, guard.memes.slowmode_delay) == (0, 3)


async def test_keeps_what_staff_changed_or_did_themselves(guard):
    guard.features_paused = True
    await guard.raid.turn_on("Sam")
    await guard.done()
    assert guard.paused_until is None
    guard.general.slowmode_delay = 60
    await guard.raid.end("Sam")
    await guard.done()
    assert guard.general.slowmode_delay == 60 and guard.memes.slowmode_delay == 3 and guard.features_paused


async def test_longer_pause_by_staff_stays(guard):
    await guard.raid.turn_on("Sam")
    await guard.done()
    theirs = guard.paused_until = discord.utils.utcnow() + timedelta(hours=5)
    await guard.raid.end("Sam")
    assert guard.paused_until == theirs


async def test_failures_are_told_and_tried_again(guard):
    guard.guild_error = fakes.forbidden()
    guard.slow_error = {guard.memes}
    await guard.join(5)
    problem = (await guard.status())["problem"]
    assert "Manage Server" in problem and "#memes" in problem and guard.general.slowmode_delay == 10
    guard.slow_error = {guard.general}
    await guard.raid.end("Sam")
    await guard.done()
    raid = await guard.status()
    assert raid["unrestored"] and "#general" in raid["problem"]
    guard.slow_error = set()
    status, _ = await guard.call("POST", "/raid/restore", {"id": str(raid["id"])})
    await guard.done()
    raid = await guard.status()
    assert status == 200 and not raid["unrestored"] and raid["problem"] == "" and guard.general.slowmode_delay == 0
    assert (await guard.call("POST", "/raid/restore", {"id": str(raid["id"])}))[0] == 409


async def test_next_raid_remembers_the_first_values(guard):
    await guard.raid.turn_on("Sam")
    await guard.done()
    guard.slow_error = {guard.memes}
    await guard.raid.end("Sam")
    await guard.done()
    guard.slow_error = set()
    await guard.set(raid_slowmode=30)
    await guard.raid.turn_on("Sam")
    await guard.done()
    assert guard.memes.slowmode_delay == 30
    await guard.raid.end("Sam")
    await guard.done()
    assert (guard.general.slowmode_delay, guard.memes.slowmode_delay) == (0, 3)
    assert await guard.store.unrestored() == []


async def test_bans_everybody_who_joined_and_takes_it_back(guard):
    raiders = await guard.join(6)
    raiders[0].roles.append(guard.moderator)
    await guard.service.trust(raiders[1].id, True)
    ask = await guard.button("raid-ask", guard.sam)
    assert "**4** members" in ask.last
    ban = ask.view.children[0].custom_id.removeprefix("serverguard:raid-ban:")
    # Whoever joins after the question was shown is not removed with the others.
    (late,) = await guard.join(1, 50)
    assert "You need" in (await guard.button("raid-ban", guard.robin, ban)).last
    assert "Removing 4" in (await guard.button("raid-ban", guard.sam, ban)).last
    assert guard.bulk == [4] and late in guard.guild.members and guard.robin in guard.guild.members
    assert (await guard.status())["counts"] == {"banned": 4, "here": 3}
    assert "4 banned" in {field.name: field.value for field in guard.alerts.messages[0].embed.fields}["Who joined"]
    status, _ = await guard.call("POST", "/raid/unban", {"id": str(guard.raid.current["id"])})
    await guard.done()
    assert status == 200 and not guard.bans and (await guard.status())["counts"]["unbanned"] == 4


async def test_bans_one_by_one_without_manage_server(guard):
    await guard.join(5)
    guard.guild.me.guild_permissions.update(manage_guild=False)
    await guard.raid.remove(1, "ban", 99)
    await guard.done()
    assert not guard.bulk and len(guard.bans) == 5


async def test_bulk_bans_come_in_parts(guard):
    await guard.join(450)
    guard.refuse = {guard.guild.members[-1].id}
    await guard.raid.remove(1, "ban", 9999)
    await guard.done()
    assert guard.bulk == [200, 200, 50] and guard.raid.job["done"] == 449 and guard.raid.job["failed"] == 1


async def test_kicks_from_the_page_but_keeps_some(guard):
    raiders = await guard.join(5)
    await guard.write(raiders[2], guard.general, "spam")
    _, overview = await guard.call("GET", "/raid")
    number = str(overview["current"])
    _, listed = await guard.call("GET", f"/raid/members?id={number}")
    assert [entry["id"] for entry in listed["members"]] == [str(raider.id) for raider in raiders]
    body = {"id": number, "how": "kick", "last": str(listed["last"]), "keep": [str(raiders[0].id)]}
    status, answer = await guard.call("POST", "/raid/remove", body)
    await guard.done()
    assert status == 200 and answer == {"count": 4} and guard.kicked == [raider.id for raider in raiders[1:]]
    assert not guard.general.messages and (await guard.status())["counts"] == {"here": 1, "kicked": 4}
    for wrong in ({"how": "burn"}, {"keep": "x"}, {"keep": [5]}, {"last": 5}, {"id": None}):
        assert (await guard.call("POST", "/raid/remove", body | wrong))[0] == 400
    assert (await guard.call("POST", "/raid/remove", body))[0] == 409
    assert (await guard.call("POST", "/raid/remove", body | {"id": "99"}))[0] == 404
    assert (await guard.call("GET", "/raid/members?id=99"))[0] == 404
    assert (await guard.call("GET", "/raid/members"))[0] == 400


async def test_by_hand_lists_who_joined_lately(guard):
    guard.robin.joined_at = discord.utils.utcnow() - timedelta(hours=1)
    guard.alex.joined_at = guard.sam.joined_at = guard.owner.joined_at = guard.robin.joined_at
    await guard.join(2)
    status, overview = await guard.call("POST", "/raid/start", {})
    await guard.done()
    assert status == 200 and overview["raids"][0]["joined"] == 2 and overview["raids"][0]["started_by"] == "Dashboard"
    assert (await guard.call("POST", "/raid/start", {}))[0] == 409
    status, answer = await guard.call("POST", "/raid/end", {"id": str(overview["current"])})
    assert status == 200 and answer["problem"] == "" and answer["current"] == 0
    assert (await guard.call("POST", "/raid/end", {"id": "1"}))[0] == 409


async def test_commands(guard):
    assert "Manage Server" in await guard.command("raid on", guard.robin)
    assert "no raid" in await guard.command("raid remove", guard.sam)
    await guard.join(2)
    assert "is on until" in await guard.command("raid on", guard.sam, minutes=60)
    assert guard.paused_until > discord.utils.utcnow() + timedelta(minutes=59)
    await guard.done()
    assert "Raid mode is on" in await guard.command("status", guard.sam)
    assert "members" in await guard.command("raid remove", guard.sam)
    assert "over" in await guard.command("raid off", guard.sam)


async def test_old_lists_are_forgotten(guard, monkeypatch):
    await guard.join(5)
    await guard.raid.end("Sam")
    await guard.done()
    now = time.time()
    monkeypatch.setattr("time.time", lambda: now + 31 * 86400)
    await guard.store.add_raid("rush", 0)
    assert await guard.store.raiders(1) == []


async def test_upgrades_a_database_of_1_0_0(doppler):
    import sqlite3

    doppler.install(ROOT / "serverguard")
    assert await doppler.registry.load("serverguard")
    await doppler.registry.unload("serverguard")
    (path,) = doppler.savedata.rglob("serverguard/data.db")
    with sqlite3.connect(path) as db:
        db.executescript("DROP TABLE raids; DROP TABLE raiders; PRAGMA user_version = 1;"
                         "INSERT INTO incidents (created_at, kind, user_id, user_name, is_bot, measure) "
                         "VALUES (1, 'trap', 5, 'x', 0, 'none');")
    db.close()
    assert await doppler.registry.load("serverguard"), doppler.registry.errors
    store = doppler.registry.loaded["serverguard"].instance.service.store
    assert await store.raids(5) == [] and (await store.totals())["trap"] == 1
