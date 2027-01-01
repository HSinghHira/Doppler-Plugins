"""Commands, history, punishments, the message log and the page of the Moderation plugin."""

import asyncio
import json
import time
from datetime import timedelta
from types import SimpleNamespace

import discord
import fakes
import pytest
from conftest import ROOT
from test_automod import Channel, Member, Posted
from test_automod import Harness as Filters

from dopplerbot import database
from dopplerbot.plugins import endpoints

DAY = 86400
ALL = {"automod", "ban", "history", "kick", "mute", "purge", "role-info", "server-info", "slowmode", "unban",
       "unmute", "user-info", "warn"}
OFFICIAL = {"ban", "kick", "mute", "unban", "unmute", "warn"}


class Harness(Filters):
    def __init__(self, doppler, http):
        super().__init__(doppler)
        self.http = http
        self.bans = {}
        self.calls = []
        self.guild.kick, self.guild.ban, self.guild.unban = self.kick, self.ban, self.unban
        self.guild.fetch_ban, self.guild.bans = self.fetch_ban, self.list_bans
        self.staff_role = self.guild.role("Staff", position=20)
        self.member_role = self.guild.role("Member", position=10)
        self.staff = Member(self.guild, "Alex", roles=[self.staff_role])
        self.staff.guild_permissions = discord.Permissions(
            moderate_members=True, kick_members=True, ban_members=True, manage_messages=True, manage_channels=True
        )
        self.admin.roles = [self.staff_role]
        self.robin.roles = [self.member_role]
        self.guild.members.append(self.staff)
        self.bot.fetch_user = self.fetch_user

    moderation = property(lambda self: self.plugin.moderation)

    async def kick(self, user, *, reason):
        self.calls.append(("kick", user.id, reason))
        self.guild.members.remove(self.guild.get_member(user.id))

    async def ban(self, user, *, reason, delete_message_seconds):
        await asyncio.sleep(0)
        self.calls.append(("ban", user.id, reason, delete_message_seconds))
        self.bans[user.id] = user
        if member := self.guild.get_member(user.id):
            self.guild.members.remove(member)

    async def unban(self, user, *, reason):
        if user.id not in self.bans:
            raise fakes.not_found()
        self.calls.append(("unban", user.id, reason))
        user = self.bans.pop(user.id)
        self.guild.tasks.append(asyncio.create_task(self.event("member_unban", self.guild, user)))

    async def fetch_ban(self, user):
        if user.id not in self.bans:
            raise fakes.not_found()
        return SimpleNamespace(user=self.bans[user.id])

    async def list_bans(self, *, limit):
        for user in list(self.bans.values()):
            yield SimpleNamespace(user=user)

    async def fetch_user(self, user_id):
        if user_id != 424242424242424242:
            raise fakes.not_found()
        return SimpleNamespace(id=user_id, name="stranger", display_name="Stranger", bot=False)

    async def run(self, name, by=None, channel=None, **arguments):
        cog = self.bot.get_cog("Hira Moderation commands")
        command = {command.qualified_name: command for command in cog.walk_app_commands()}[name]
        interaction = fakes.Interaction(by or self.staff, channel or self.general)
        try:
            for check in command.checks:
                await discord.utils.maybe_coroutine(check, interaction)
            await command.callback(cog, interaction, **arguments)
        except Exception as error:
            await cog.cog_app_command_error(interaction, error)
        await self.settle()
        return interaction.last

    async def settle(self):
        """Let the events that Discord sends back arrive."""
        while self.guild.tasks:
            await self.guild.tasks.pop()

    async def call(self, method, path, body=None, **options):
        if body is not None:
            options["json"] = body
        async with self.http.request(method, f"/automod{path}", **options) as response:
            result = response.status, await response.json()
        await self.settle()
        return result

    async def actions(self, user=None):
        return [case["action"] for case in (await self.store.cases((user or self.robin).id, 100))[::-1]]


@pytest.fixture
async def mod(doppler, http):
    harness = Harness(doppler, http)
    doppler.install(ROOT / "automod")
    assert await doppler.registry.load("automod"), doppler.registry.errors
    await harness.set(log_channel_id=harness.logs.id, banned_words="badword", spam_messages=0, repeat_limit=0)
    yield harness
    await harness.settle()


def travel(monkeypatch, seconds):
    now = time.time()
    monkeypatch.setattr("time.time", lambda: now + seconds)


def install_rival(doppler, commands=("kick", "ban", "warn")):
    """Something like the official plugin, which registers commands with the same names."""
    folder = doppler.plugins / "moderation"
    folder.mkdir()
    (folder / "plugin.json").write_text(json.dumps({
        "id": "moderation", "name": "Moderation Essentials", "version": "1.0.0", "api_version": "2.1",
        "description": "x", "author": "x", "icon": "x", "entrypoint": "plugin.py", "requirements": [],
        "default_enabled": True,
    }))
    methods = "".join(
        f"    @app_commands.command(name='{name}', description='x')\n"
        f"    async def c_{name}(self, interaction: discord.Interaction): pass\n" for name in commands
    )
    (folder / "plugin.py").write_text(
        "import discord\nfrom discord import app_commands\nfrom discord.ext import commands\n"
        "from dopplerbot.plugins.api import Plugin\n"
        f"class ModerationCog(commands.Cog):\n{methods}"
        "class P(Plugin):\n    async def setup(self): await self.ctx.add_cog(ModerationCog())\n"
    )


def names(harness):
    return {command.name for command in harness.bot.tree.get_commands()}


# ------------------------------------------------------------- loading and updating


async def test_reloading_leaves_nothing_behind(mod):
    for _ in range(2):
        background = mod.plugin._background
        assert await mod.registry.reload("automod"), mod.registry.errors
        assert background.done() and names(mod) == ALL and len(endpoints.declared()) == 14
    await mod.registry.unload("automod")
    assert names(mod) == set() and not any(mod.bot.extra_events.values()) and endpoints.declared() == []


async def test_works_untrusted_with_dopplers_form(mod):
    mod.doppler.set_trusted(False)
    assert await mod.registry.reload("automod")
    assert names(mod) == ALL and endpoints.declared() == []
    (entry,) = await mod.registry.describe()
    assert {"banned_words", "kick_after", "log_messages"} <= {field["key"] for field in entry["settings_schema"]}
    mod.doppler.set_trusted(True)
    assert await mod.registry.reload("automod")
    (entry,) = await mod.registry.describe()
    assert entry["settings_schema"] == []


async def test_update_from_automod_keeps_the_settings(doppler, http):
    stored = {  # Every setting of AutoMod 1.0.0.
        "log_channel_id": "5", "exempt_role_id": "6", "banned_words": "one\ntwo", "block_invites": "false",
        "allowed_invites": "abc", "spam_messages": "9", "spam_seconds": "7", "repeat_limit": "5",
        "mention_limit": "12", "notify": "false", "timeout_after": "4", "timeout_minutes": "30",
        "ignored_channels": "[7, 8]",
    }
    for key, value in stored.items():
        await database.set_settings(key, value, "automod")
    harness = Harness(doppler, http)
    doppler.install(ROOT / "automod")
    assert await doppler.registry.load("automod"), doppler.registry.errors
    rows = await database.get_settings_by_category("automod")
    assert {key: rows[key] for key in stored} == stored
    config = await harness.moderation.config()
    assert config.ignored == {7, 8} and config.words == "one\ntwo" and not config.block_invites
    assert [(step.action, step.count) for step in config.steps] == [("ban", 0), ("kick", 0), ("mute", 4)]
    assert config.steps[2].window == 3600 and config.steps[2].seconds == 1800
    # New filters and the message log stay off until somebody turns them on.
    assert not (config.block_links or config.caps_percent or config.emoji_limit or config.spoiler_limit
                or config.block_zalgo or config.log_messages)


async def test_failed_setup_can_be_repeated(mod, monkeypatch):
    await mod.registry.unload("automod")
    monkeypatch.setattr(mod.bot, "add_listener", lambda *_: 1 / 0)
    assert not await mod.registry.load("automod")
    monkeypatch.undo()
    assert await mod.registry.load("automod") and names(mod) == ALL


# --------------------------------------------------------- next to the official plugin


@pytest.mark.parametrize("first", ["automod", "moderation"])
async def test_the_official_plugin_goes_first(mod, first):
    await mod.registry.unload("automod")
    install_rival(mod.doppler)
    mod.registry.discover()
    for plugin_id in (first, {"automod": "moderation", "moderation": "automod"}[first]):
        assert await mod.registry.load(plugin_id), mod.registry.errors
    assert mod.bot.tree.get_command("ban").binding.qualified_name == "ModerationCog"
    assert mod.moderation.missing == OFFICIAL and {"purge", "history", "automod"} <= names(mod)
    clash = (await mod.call("GET", "/overview"))[1]["clash"]
    assert "Moderation Essentials is turned on" in clash and "/ban" in clash and "Reload" in clash
    assert "Moderation Essentials" in await mod.run("automod status", by=mod.admin)
    assert (await mod.post("badword")).gone

    # Reloading this one must not take the other's commands away.
    assert await mod.registry.reload("automod") and mod.bot.tree.get_command("ban")
    # The order the README gives.
    await mod.registry.set_enabled("moderation", False)
    assert "Another plugin had" in (await mod.call("GET", "/overview"))[1]["clash"]
    assert await mod.registry.reload("automod") and names(mod) == ALL
    assert (await mod.call("GET", "/overview"))[1]["clash"] is None


async def test_the_official_plugin_turned_on_later(mod):
    install_rival(mod.doppler)
    mod.registry.discover()
    assert not await mod.registry.set_enabled("moderation", True)
    assert names(mod) == ALL
    assert "cannot start next to this plugin" in (await mod.call("GET", "/overview"))[1]["clash"]


async def test_commands_of_an_unknown_plugin(mod):
    await mod.registry.unload("automod")

    @discord.app_commands.command(name="purge", description="x")
    async def other(interaction: discord.Interaction):
        pass

    mod.bot.tree.add_command(other)
    assert await mod.registry.load("automod")
    assert mod.moderation.missing == {"purge"} and mod.bot.tree.get_command("purge") is other
    mod.bot.tree.remove_command("purge")


# ------------------------------------------------------------------- staff commands


async def test_warn(mod):
    answer = await mod.run("warn", member=mod.robin, reason="Be *nice*")
    assert "Warned **robin**. Entry #1." in answer
    assert "You were warned" in mod.robin.private[0] and "Be \\*nice\\*" in mod.robin.private[0]
    title, _, fields = mod.reports()[0]
    assert title == "⚠️ Warned" and fields["By"] == mod.staff.mention and "robin" in fields["Member"]
    mod.robin.dm_error = fakes.forbidden()
    assert "could not be told" in await mod.run("warn", member=mod.robin, reason="x")
    await mod.set(dm_member=False)
    assert "could not be told" not in await mod.run("warn", member=mod.admin, by=mod.guild.me, reason="x")


async def test_mute_and_unmute(mod):
    answer = await mod.run("mute", member=mod.robin, duration="1h 30m", reason="Calm down")
    assert "until <t:" in answer and mod.robin.timed_out[0] == timedelta(minutes=90)
    assert mod.robin.timed_out[1] == "alex: Calm down"
    assert await mod.store.running() == []  # Discord ends this by itself.
    assert "Unmuted" in await mod.run("unmute", member=mod.robin)
    assert not mod.robin.is_timed_out()
    assert "not muted" in await mod.run("unmute", member=mod.robin)
    assert await mod.actions() == ["mute", "unmute"]


async def test_a_mute_without_an_end_is_renewed(mod, monkeypatch):
    assert "until somebody ends it" in await mod.run("mute", member=mod.robin)
    (item,) = await mod.store.running()
    assert item["ends_at"] is None and mod.robin.timed_out[0] == timedelta(days=28, seconds=-60)
    first = item["applied_until"]
    await mod.moderation.round()
    assert (await mod.store.running())[0]["applied_until"] == first
    travel(monkeypatch, 27.5 * DAY)
    await mod.moderation.round()
    await mod.settle()
    assert (await mod.store.running())[0]["applied_until"] > first + 20 * DAY
    assert await mod.actions() == ["mute"]
    assert "Unmuted" in await mod.run("unmute", member=mod.robin)
    assert await mod.store.running() == []


async def test_long_mute_ends(mod, monkeypatch):
    await mod.run("mute", member=mod.robin, duration="40d")
    assert len(await mod.store.running()) == 1
    travel(monkeypatch, 41 * DAY)
    await mod.moderation.round()
    assert await mod.store.running() == []


async def test_ending_a_long_mute_in_discord_wins(mod, monkeypatch):
    await mod.run("mute", member=mod.robin)
    await mod.robin.timeout(None, reason="by hand")
    await mod.settle()
    assert await mod.store.running() == []
    # The same while the bot was offline: it only sees that the timeout is gone.
    await mod.run("mute", member=mod.robin)
    mod.robin.timed_out_until = None
    travel(monkeypatch, 27.5 * DAY)
    await mod.moderation.round()
    assert await mod.store.running() == [] and not mod.robin.is_timed_out()


async def test_leaving_does_not_end_a_mute(mod):
    await mod.run("mute", member=mod.robin)
    mod.guild.members.remove(mod.robin)
    mod.robin.timed_out_until = None
    mod.guild.members.append(mod.robin)
    await mod.event("member_join", mod.robin)
    await mod.settle()
    assert mod.robin.is_timed_out() and len(await mod.store.running()) == 1


async def test_kick(mod):
    await mod.run("kick", member=mod.robin, reason="Bye")
    assert mod.calls == [("kick", mod.robin.id, "alex: Bye")]
    assert "You were kicked" in mod.robin.private[0]
    assert "not on this server" in await mod.run("kick", member=mod.robin)


async def test_temporary_ban(mod, monkeypatch):
    answer = await mod.run("ban", user=mod.robin, duration="7d", reason="Spam", delete_messages=3600)
    assert "until <t:" in answer and mod.calls == [("ban", mod.robin.id, "alex: Spam", 3600)]
    assert "**Ends:**" in mod.robin.private[0]
    travel(monkeypatch, 6 * DAY)
    await mod.moderation.round()
    assert mod.robin.id in mod.bans
    # It also ends after a restart.
    assert await mod.registry.reload("automod")
    travel(monkeypatch, 2 * DAY)
    await mod.moderation.round()
    await mod.settle()
    assert mod.bans == {} and await mod.store.running() == []
    assert await mod.actions() == ["ban", "unban"]
    assert mod.reports()[-1][2]["By"] == "Automatic"


async def test_a_ban_that_cannot_end_yet_is_tried_again(mod, monkeypatch):
    await mod.run("ban", user=mod.robin, duration="1h")
    mod.guild.me.guild_permissions = discord.Permissions.none()
    travel(monkeypatch, 2 * 3600)
    await mod.moderation.round()
    assert len(await mod.store.running()) == 1
    mod.guild.me.guild_permissions = discord.Permissions(ban_members=True)
    await mod.moderation.round()
    assert mod.bans
    travel(monkeypatch, 3700)
    await mod.moderation.round()
    assert mod.bans == {}


async def test_unbanning_by_hand_ends_a_temporary_ban(mod, monkeypatch):
    await mod.run("ban", user=mod.robin, duration="1h")
    await mod.unban(mod.robin, reason="by hand")
    await mod.settle()
    assert await mod.store.running() == []
    # A later ban for good is not lifted by the old one.
    await mod.run("ban", user=mod.robin, duration="1h")
    await mod.run("ban", user=mod.robin)
    travel(monkeypatch, 2 * 3600)
    await mod.moderation.round()
    assert mod.robin.id in mod.bans


async def test_unban(mod):
    stranger = await mod.fetch_user(424242424242424242)
    await mod.run("ban", user=stranger)
    for text in (str(stranger.id), f"<@{stranger.id}>", "Stranger"):
        mod.bans[stranger.id] = stranger
        stranger.global_name = None
        assert "Unbanned" in await mod.run("unban", user=text)
    for text in ("nobody", "1", "9" * 30, ""):
        assert "is banned" in await mod.run("unban", user=text)


async def test_who_cannot_be_punished(mod):
    owner = Member(mod.guild, "Owner")
    owner.guild_permissions = discord.Permissions.all()
    mod.guild.owner_id = owner.id
    boss = Member(mod.guild, "Boss", roles=[mod.guild.role("Boss", position=90)])
    chief = Member(mod.guild, "Chief", admin=True)
    robot = Member(mod.guild, "Robot")
    robot.bot = True
    vip = mod.guild.role("VIP", position=2)
    star = Member(mod.guild, "Star", roles=[vip])
    mod.guild.members += [owner, boss, chief, robot, star]
    await mod.run("automod immune", by=mod.admin, role=vip)
    mod.guild.me.name = "doppler"
    cases = [
        (owner, "warn", "owner"), (mod.guild.me, "kick", "itself"), (mod.staff, "warn", "yourself"),
        (mod.admin, "warn", "not below yours"), (robot, "warn", "Bots"), (star, "ban", "immune"),
        (chief, "mute", "administrators"),
    ]
    for member, action, expected in cases:
        options = {"user" if action == "ban" else "member": member, "reason": "x"}
        assert expected in await mod.run(action, **options), action
    assert "not below the bot's" in await mod.run("kick", by=owner, member=boss)
    assert mod.calls == [] and await mod.store.cases(None, 10) == []
    assert "can be punished" in await mod.run("automod immune", by=mod.admin, role=vip, immune=False)
    assert "Banned" in await mod.run("ban", user=star)


async def test_missing_permissions(mod):
    mod.guild.me.guild_permissions = discord.Permissions.none()
    for action, needed in (("mute", "Timeout Members"), ("kick", "Kick Members")):
        assert needed in await mod.run(action, member=mod.robin)
    assert mod.robin.private == []
    mod.guild.me.guild_permissions = discord.Permissions(moderate_members=True)
    mod.robin.timeout_error = fakes.forbidden()
    assert "Discord refused" in await mod.run("mute", member=mod.robin)
    mod.robin.timeout_error = fakes.http_error(discord.HTTPException, 500)
    assert "reported an error" in await mod.run("mute", member=mod.robin)
    assert await mod.actions() == [] and mod.robin.private == []


async def test_commands_need_permissions(mod):
    mod.robin.guild_permissions = discord.Permissions.none()
    for name, needed, options in (
        ("warn", "Timeout Members", {"member": mod.staff, "reason": "x"}),
        ("kick", "Kick Members", {"member": mod.staff}),
        ("ban", "Ban Members", {"user": mod.staff}), ("unban", "Ban Members", {"user": "x"}),
        ("mute", "Timeout Members", {"member": mod.staff}), ("unmute", "Timeout Members", {"member": mod.staff}),
        ("purge", "Manage Messages", {"amount": 1}), ("slowmode", "Manage Channels", {"interval": "off"}),
        ("history show", "Timeout Members", {"user": mod.staff}), ("history remove", "Timeout Members", {"entry": 1}),
        ("history clear", "Manage Server", {"user": mod.staff}),
        ("automod immune", "Manage Server", {"role": mod.staff_role}),
    ):
        assert needed in await mod.run(name, by=mod.robin, **options), name
    for command in mod.bot.tree.get_commands():
        assert command.default_permissions and command.default_permissions.value and command.guild_only


@pytest.mark.parametrize("text, seconds", [
    ("10m", 600), ("1h 30m", 5400), ("2 Days", 2 * DAY), ("1w", 7 * DAY), ("90 sec", 90),
    ("10", None), ("m", None), ("0m", None), ("5 months", None), ("400d", None), ("-5m", None), ("99999999w", None),
])
async def test_durations(mod, text, seconds):
    answer = await mod.run("mute", member=mod.robin, duration=text)
    if seconds:
        assert mod.robin.timed_out[0] == timedelta(seconds=seconds)
    else:
        assert "❌" in answer and mod.robin.timed_out is None


# ---------------------------------------------------------------------------- history


async def test_history_shows_removes_and_clears(mod):
    assert "no history" in await mod.run("history show", user=mod.robin)
    await mod.post("badword")
    await mod.run("warn", member=mod.robin, reason="Again")
    shown = await mod.run("history show", user=mod.robin)
    assert "2 entries, 2 of them warnings" in shown and "Automatic: Banned words: badword" in shown
    assert f"{mod.staff.mention}: Again" in shown
    assert "Removed entry #1" in await mod.run("history remove", entry=1)
    assert "does not exist" in await mod.run("history remove", entry=1)
    await mod.set(log_messages=True)
    await mod.post("hello")
    assert "`confirm`" in await mod.run("history clear", by=mod.admin, user=mod.robin)
    cleared = await mod.run("history clear", by=mod.admin, user=mod.robin, confirm=True)
    assert "1 entry and 1 saved message" in cleared
    assert await mod.actions() == [] and await mod.store.copy(1) is None
    assert [title for title, _, _ in mod.reports()][-2:] == ["🗑️ Entry removed", "🗑️ History cleared"]


async def test_staff_cannot_change_their_own_history(mod):
    await mod.store.add_case(mod.staff.id, "alex", "warn", "x", 1, "sam", False)
    assert "your own" in await mod.run("history remove", entry=1)
    assert await mod.actions(mod.staff) == ["warn"]


async def test_a_long_history_fits_in_a_message(mod):
    for _ in range(40):
        await mod.store.add_case(mod.robin.id, "robin", "warn", "*" * 400, 1, "sam", False)
    shown = await mod.run("history show", user=mod.robin)
    assert len(shown) <= 2000 and "older" in shown.splitlines()[-1]


async def test_old_entries_are_deleted(mod, monkeypatch):
    await mod.run("warn", member=mod.robin, reason="x")
    travel(monkeypatch, 366 * DAY)
    await mod.set(history_days=0)
    await mod.moderation.round()
    assert await mod.actions() == ["warn"]
    await mod.set(history_days=365)
    travel(monkeypatch, 3700)
    await mod.moderation.round()
    assert await mod.actions() == []


# ------------------------------------------------------------------- repeat offenders


async def test_staff_and_filters_share_one_count(mod):
    await mod.run("warn", member=mod.robin, reason="x")
    await mod.post("badword")
    # Warnings survive a restart.
    assert await mod.registry.reload("automod")
    answer = await mod.run("warn", member=mod.robin, reason="x")
    assert "Muted until" in answer and "3 warnings within 1 hour" in answer and mod.robin.is_timed_out()
    assert await mod.actions() == ["warn", "warn", "warn", "mute"]


async def test_nobody_is_kicked_or_banned_by_default(mod):
    for _ in range(12):
        mod.robin.timed_out_until = None
        await mod.post("badword")
    assert mod.calls == []


async def test_steps(mod, monkeypatch):
    await mod.set(timeout_after=2, kick_after=3, ban_after=5, ban_days=7)
    results = []
    for _ in range(5):
        if mod.robin not in mod.guild.members:
            mod.guild.members.append(mod.robin)
        mod.robin.timed_out_until = None
        await mod.post("badword")
        results.append((await mod.actions())[-1])
    assert results == ["warn", "mute", "kick", "mute", "ban"]
    assert [call[0] for call in mod.calls] == ["kick", "ban"]
    (item,) = await mod.store.running()
    assert item["ends_at"] - time.time() == pytest.approx(7 * DAY, abs=5)


async def test_a_step_that_fails_leaves_the_milder_one(mod):
    await mod.set(timeout_after=1, ban_after=1)
    mod.guild.me.guild_permissions = discord.Permissions(moderate_members=True)
    await mod.post("badword")
    result = next(fields["Result"] for title, _, fields in mod.reports() if "Result" in fields)
    assert "Should be banned" in result and "Ban Members" in result and mod.robin.is_timed_out()


async def test_old_warnings_do_not_lead_to_a_ban(mod, monkeypatch):
    await mod.set(timeout_after=0, ban_after=2, count_days=10)
    await mod.post("badword")
    travel(monkeypatch, 11 * DAY)
    await mod.post("badword")
    assert mod.calls == []


# --------------------------------------------------------------------------- filters


async def rule(mod, **rules):
    body = {name: {"action": "both", "channels": [], "roles": [], **options} for name, options in rules.items()}
    status, answer = await mod.call("PUT", "/settings", {"rules": body})
    assert status == 200, answer


@pytest.mark.parametrize("key, value, bad, good", [
    ("block_links", True, "see https://evil.example/x", "see example.com and https://tenor.com/view/1"),
    ("block_links", True, "http://user@evil.example", "https://www.tenor.com/a https://discord.com/channels/1"),
    ("block_links", True, "https://tenor.com.evil.example", "no link"),
    ("caps_percent", 70, "WHY IS NOBODY ANSWERING", "OK LOL"),
    ("caps_percent", 70, "ПОЧЕМУ ВСЕ МОЛЧАТ", "Nice weather in the USA today"),
    ("emoji_limit", 3, "😀😀👨‍👩‍👧🇩🇪", "😀 👨‍👩‍👧 🇩🇪 12345"),
    ("emoji_limit", 1, "<:a_b:123456789012345678><a:cc:123456789012345678>", "<:a_b:123456789012345678>"),
    ("spoiler_limit", 2, "||a|| ||b|| ||c||", "||a|| ||b||"),
    ("block_zalgo", True, "h̸̡̢e̸̡̢l̸̡̢l̴̡̢̛o", "Việt Nam, naïve, שָׁלוֹם"),
])
async def test_new_filters(mod, key, value, bad, good):
    assert not (await mod.post(bad)).gone
    await mod.set(**{key: value})
    assert (await mod.post(bad)).gone
    assert not (await mod.post(good)).gone


async def test_what_a_filter_does(mod):
    await rule(mod, words={"action": "delete"})
    assert (await mod.post("badword")).gone and await mod.actions() == []
    await rule(mod, words={"action": "warn"})
    message = await mod.post("badword")
    assert not message.gone and await mod.actions() == ["warn"]
    assert "Please follow the rules" not in mod.general.notices[-1].content  # One notice in 10 seconds.
    await mod.edit(message, "badword!")
    assert await mod.actions() == ["warn"]
    # When several filters object, the message goes if one of them says so.
    await mod.set(caps_percent=50)
    await rule(mod, caps={"action": "delete"})
    assert (await mod.post("BADWORD IS LOUD")).gone and await mod.actions() == ["warn", "warn"]


async def test_exceptions_for_one_filter(mod):
    await mod.set(block_links=True)
    await rule(mod, links={"channels": [str(mod.other.id)], "roles": [str(mod.member_role.id)]})
    kim = Member(mod.guild, "Kim")
    mod.guild.members.append(kim)
    assert not (await mod.post("https://a.example")).gone
    assert (await mod.post("https://a.example", author=kim)).gone
    assert not (await mod.post("https://a.example", author=kim, channel=mod.other)).gone
    assert (await mod.post("badword", channel=mod.other)).gone


async def test_spam_filter_leaves_its_excluded_channels_alone(mod):
    await mod.set(spam_messages=3)
    await rule(mod, spam={"channels": [str(mod.other.id)]})
    fine = [await mod.post(f"{number}", channel=mod.other) for number in range(5)]
    first = await mod.post("a")
    assert not first.gone
    await mod.post("b")
    assert (await mod.post("c")).gone and first.gone
    assert not any(message.gone for message in fine)


async def test_immune_members_are_not_checked(mod):
    await mod.set(immune_roles=json.dumps([mod.member_role.id]))
    assert not (await mod.post("badword")).gone


# ------------------------------------------------------------------- purge and slowmode


async def test_purge(mod):
    channel = mod.general
    messages = [Posted([mod.robin, mod.admin][n % 2], channel, str(n)) for n in range(6)]
    for message in messages:
        message.pinned = False
    messages[5].pinned = True
    answer = await mod.run("purge", amount=2)
    assert "Deleted 2 messages" in answer and channel.messages == [*messages[:3], messages[5]]
    answer = await mod.run("purge", amount=50, member=mod.robin)
    assert "Deleted 2 messages from" in answer and channel.messages == [messages[1], messages[5]]
    messages[1].created_at -= timedelta(days=20)
    assert "nothing to delete" in await mod.run("purge", amount=5)
    channel.deny(mod.guild.me, "manage_messages")
    Posted(mod.robin, channel, "x").pinned = False
    assert "Manage Messages" in await mod.run("purge", amount=1)


async def test_slowmode(mod):
    set_to = []

    async def edit(*, slowmode_delay, reason):
        set_to.append(slowmode_delay)

    mod.general.edit = edit
    assert "once every 10 seconds" in await mod.run("slowmode", interval="10s")
    assert "off" in await mod.run("slowmode", interval="Off")
    assert "too long" in await mod.run("slowmode", interval="7h")
    assert set_to == [10, 0]


# ------------------------------------------------------------------------ message log


async def delete(mod, *messages):
    payload = SimpleNamespace(message_id=messages[0].id, message_ids={message.id for message in messages})
    await mod.event("raw_message_delete" if len(messages) == 1 else "raw_bulk_message_delete", payload)


async def edit(mod, message, text):
    message.jump_url = "https://discord.com/channels/1/2/3"
    await mod.edit(message, text)


async def test_messages_are_not_stored_until_it_is_turned_on(mod):
    message = await mod.post("hello")
    assert await mod.store.copy(message.id) is None
    await delete(mod, message)
    await edit(mod, message, "bye")
    assert mod.logs.messages == []


async def test_edits_and_deletions(mod):
    await mod.set(log_messages=True)
    message = await mod.post("he`llo", files=["cat.png"])
    await edit(mod, message, "he`llo")  # Only a link preview, for example.
    assert mod.logs.messages == []
    await edit(mod, message, "bye")
    title, _, fields = mod.reports()[0]
    assert title == "✏️ Message edited" and "he'llo" in fields["Before"] and "bye" in fields["After"]
    await delete(mod, message)
    title, text, fields = mod.reports()[1]
    assert title == "🗑️ Message deleted" and "bye" in text and fields["Files"] == "cat.png"
    assert await mod.store.copy(message.id) is None
    many = [await mod.post(f"number {number}") for number in range(3)]
    await delete(mod, *many)
    sent = mod.logs.messages[-1]
    assert "3 messages" in sent.embed.description
    written = sent.file.fp.read().decode().splitlines()
    assert len(written) == 3 and written[0].endswith(f"robin ({mod.robin.id}): number 0")


async def test_what_the_message_log_leaves_out(mod):
    secret = Channel(mod.guild, "secret")
    mod.guild.channels.append(secret)
    await mod.set(log_messages=True, unlogged_channels=json.dumps([secret.id]))
    robot = Member(mod.guild, "Robot")
    robot.bot = True
    for message in (
        await mod.post("x", channel=secret), await mod.post("x", channel=mod.logs), await mod.post("x", author=robot),
    ):
        assert await mod.store.copy(message.id) is None
        await delete(mod, message)
    mod.logs.messages = [message for message in mod.logs.messages if message.author is mod.guild.me]
    assert mod.logs.messages == []
    # A filter reports what it deletes, so this does not report it again.
    message = await mod.post("badword")
    assert message.gone and len(mod.logs.messages) == 1
    await delete(mod, message)
    assert len(mod.logs.messages) == 1 and await mod.store.copy(message.id) is None


async def test_copies_have_a_channel_of_their_own_and_a_limit(mod, monkeypatch):
    await mod.set(log_messages=True, message_log_channel_id=mod.other.id, message_days=2)
    await mod.moderation.round()
    message = await mod.post("hello")
    travel(monkeypatch, DAY)
    await mod.moderation.round()
    assert await mod.store.copy(message.id)
    travel(monkeypatch, 1.1 * DAY)
    await mod.moderation.round()
    assert await mod.store.copy(message.id) is None
    message = await mod.post("again")
    await delete(mod, message)
    assert mod.other.messages[-1].embed.title == "🗑️ Message deleted" and mod.logs.messages == []
    # Turning it off deletes the rest.
    message = await mod.post("last")
    await mod.set(log_messages=False)
    await mod.moderation.round()
    assert await mod.store.copy(message.id) is None


# -------------------------------------------------------------------------- the page


async def test_overview_and_member(mod):
    await mod.run("mute", member=mod.robin, reason="x")
    status, body = await mod.call("GET", "/overview")
    assert status == 200 and body["totals"] == {"mute": 1} and body["problems"] == []
    assert body["recent"][0]["user_id"] == str(mod.robin.id) == body["running"][0]["user_id"]
    _, body = await mod.call("GET", f"/member?id={mod.robin.id}")
    assert body["muted"] and body["here"] and body["count"] == {"mute": 1} and not body["immune"]
    for bad in ("", "0", "x", "-1", "9" * 25, "true"):
        assert (await mod.call("GET", f"/member?id={bad}"))[0] == 400
    assert (await mod.call("GET", "/member?id=999999999999999999"))[0] == 404


async def test_search(mod):
    await mod.run("warn", member=mod.robin, reason="x")
    await mod.run("kick", member=mod.robin)
    for text in ("ROB", "@robin", "obi"):
        _, body = await mod.call("GET", "/members", params={"q": text})
        assert body["members"] == [{
            "id": str(mod.robin.id), "warnings": 1, "name": "robin", "display_name": "robin", "here": False,
        }]
    _, body = await mod.call("GET", "/members", params={"q": "alex"})
    assert body["members"][0]["here"]
    assert (await mod.call("GET", "/members", params={"q": "%"}))[1]["members"] == []
    _, body = await mod.call("GET", "/members", params={"q": "424242424242424242"})
    assert body["members"][0]["name"] == "stranger"
    assert (await mod.call("GET", "/members"))[0] == 400


async def test_acting_from_the_page(mod):
    robin = str(mod.robin.id)
    status, body = await mod.call("POST", "/act", {"id": robin, "action": "mute", "minutes": 60, "reason": "Hm"})
    assert status == 200 and "Muted" in body["message"] and mod.robin.timed_out == (timedelta(hours=1), "Dashboard: Hm")
    assert mod.reports()[-1][2]["By"] == "Dashboard"
    # A ban of somebody who was never here.
    stranger = "424242424242424242"
    assert (await mod.call("POST", "/act", {"id": stranger, "action": "ban", "delete_hours": 24}))[0] == 200
    assert mod.calls[-1] == ("ban", int(stranger), "Dashboard: no reason given", DAY)
    assert (await mod.call("POST", "/act", {"id": stranger, "action": "unban"}))[0] == 200
    assert (await mod.call("POST", "/act", {"id": stranger, "action": "unban"}))[0] == 404
    for bad in (
        {}, {"id": robin}, {"id": robin, "action": "explode"}, {"id": robin, "action": ["ban"]},
        {"id": robin, "action": "warn"}, {"id": robin, "action": "warn", "reason": 5},
        {"id": robin, "action": "warn", "reason": "x" * 401}, {"id": robin, "action": "warn", "reason": "\ud800"},
        {"id": robin, "action": "mute", "minutes": True}, {"id": robin, "action": "mute", "minutes": 0},
        {"id": robin, "action": "mute", "minutes": 10**9}, {"id": robin, "action": "ban", "delete_hours": 169},
        {"id": True, "action": "ban"}, {"id": 1.5, "action": "ban"},
    ):
        assert (await mod.call("POST", "/act", bad))[0] == 400, bad
    case_id = (await mod.store.cases(mod.robin.id, 1))[0]["id"]
    assert (await mod.call("POST", "/history/remove", {"id": case_id}))[0] == 200
    assert (await mod.call("POST", "/history/remove", {"id": case_id}))[0] == 404
    assert (await mod.call("POST", "/history/clear", {"id": stranger}))[0] == 200
    assert (await mod.call("POST", "/history/clear", {"id": stranger}))[0] == 404


async def test_settings_on_the_page(mod):
    category = mod.guild.category("Area")
    status, body = await mod.call("GET", "/settings")
    assert status == 200 and [field["key"] for field in body["fields"]] == [
        setting.key for setting in mod.plugin.SETTINGS if not setting.hidden
    ]
    known = {field["key"] for field in body["fields"]}
    assert {key for item in body["rules"] for key in item["keys"]} | set(body["everywhere"]) <= known
    assert str(category.id) in [item["id"] for item in body["options"]["channels"]]
    assert str(mod.guild.id) not in [item["id"] for item in body["options"]["roles"]]

    change = {
        "values": {"kick_after": 5}, "lists": {"ignored_channels": [str(category.id)]},
        "rules": {"links": {"action": "delete", "channels": [], "roles": [str(mod.staff_role.id)]}},
    }
    status, body = await mod.call("PUT", "/settings", change)
    assert status == 200 and body["lists"]["ignored_channels"] == [str(category.id)]
    links = next(item for item in body["rules"] if item["id"] == "links")
    assert links["action"] == "delete" and links["roles"] == [str(mod.staff_role.id)]
    config = await mod.moderation.config()
    assert config.steps[1].count == 5 and config.ignored == {category.id} and config.rule("links").action == "delete"
    # A channel that was deleted since stays in the list without getting in the way.
    mod.guild.channels.remove(category)
    assert (await mod.call("PUT", "/settings", {"lists": {"ignored_channels": [str(category.id)]}}))[0] == 200


async def test_wrong_settings_change_nothing(mod):
    fine = {"action": "both", "channels": [], "roles": []}
    before = await mod.plugin.settings.all()
    for bad in (
        {"lists": []}, {"lists": {"rules": []}}, {"lists": {"immune_roles": "x"}}, {"lists": {"immune_roles": [5]}},
        {"lists": {"immune_roles": ["5"]}}, {"lists": {"immune_roles": [str(mod.guild.id)]}},
        {"rules": []}, {"rules": {"nope": fine}}, {"rules": {"links": None}},
        {"rules": {"links": {**fine, "action": "ban"}}}, {"rules": {"links": {**fine, "action": []}}},
        {"rules": {"links": {**fine, "channels": ["5"]}}}, {"rules": {"links": {"action": "both"}}},
        {"values": {"nope": 1}}, {"values": {"kick_after": 51}}, {"values": {"rules": "{}"}},
    ):
        good = {"values": {"kick_after": 7}, "lists": {"unlogged_channels": [str(mod.other.id)]}}
        assert (await mod.call("PUT", "/settings", {**good, **bad}))[0] == 400, bad
        assert await mod.plugin.settings.all() == before, bad
    assert (await mod.call("PUT", "/settings", data=b"["))[0] == 400
    assert (await mod.call("PUT", "/settings", data=b"x" * 300_000))[0] == 413


async def test_damaged_settings_do_not_stop_the_filters(mod):
    for value in ("", "null", "[1", '{"words": 5, "links": {"action": 3, "channels": "x", "roles": [null, true]}}'):
        await mod.set(rules=value, immune_roles=value, unlogged_channels=value, ignored_channels=value)
        assert (await mod.post("badword")).gone


async def test_testing_a_text(mod):
    _, body = await mod.call("POST", "/test", {"text": "a badword"})
    assert body["found"] == [{"rule": "words", "name": "Banned words", "detail": "badword", "action": "both"}]
    assert (await mod.call("POST", "/test", {"text": " "}))[0] == 400
    assert await mod.actions() == []


async def test_not_connected_yet(mod):
    mod.bot.online.clear()
    status, body = await mod.call("GET", "/overview")
    assert status == 200 and body["connected"] is False
    assert (await mod.call("GET", "/settings"))[1]["options"] == {"channels": [], "roles": []}
    assert (await mod.call("POST", "/act", {"id": str(mod.robin.id), "action": "kick"}))[0] == 503
    assert (await mod.call("GET", "/members", params={"q": "x"}))[0] == 503
    assert "still connecting" in await mod.run("kick", member=mod.robin)


async def test_unloading_waits_for_running_work(mod):
    moderation, started, go_on = mod.moderation, asyncio.Event(), asyncio.Event()
    ban = mod.guild.ban

    async def slow(*arguments, **options):
        started.set()
        await go_on.wait()
        await ban(*arguments, **options)

    mod.guild.ban = slow
    acting = asyncio.create_task(mod.run("ban", user=mod.robin, duration="1h"))
    await started.wait()
    unloading = asyncio.create_task(mod.registry.unload("automod"))
    await asyncio.sleep(0.01)
    assert moderation.work.stopping and not unloading.done()
    await mod.post("badword")  # Refused quietly.
    go_on.set()
    assert "Banned" in await acting
    await unloading
    assert await mod.registry.load("automod")
    assert await mod.actions() == ["ban"] and len(await mod.store.running()) == 1


async def test_two_decisions_at_once(mod):
    answers = await asyncio.gather(*(mod.run("ban", user=mod.robin, duration="1h") for _ in range(2)))
    assert all("Banned" in answer for answer in answers) and len(await mod.store.running()) == 1


async def test_information(mod):
    mod.robin.joined_at = None
    mod.guild.member_count, mod.guild.voice_channels, mod.guild.icon = 4, [], None
    mod.guild.premium_subscription_count, mod.guild.premium_tier = 0, 0
    mod.guild.created_at = discord.utils.utcnow()
    shown = {}

    class Interaction(fakes.Interaction):
        async def _send(self, content=None, *, embed=None, **options):
            shown.update({field.name: field.value for field in embed.fields})

    cog = mod.bot.get_cog("Hira Moderation commands")
    await mod.run("warn", member=mod.robin, reason="x")
    await cog.user_info.callback(cog, Interaction(mod.robin, mod.general), mod.robin)
    assert "History" not in shown and shown["Joined"] == "unknown"
    await cog.user_info.callback(cog, Interaction(mod.staff, mod.general), mod.robin)
    assert shown["History"] == "1 warnings"
    await cog.server_info.callback(cog, Interaction(mod.robin, mod.general))
    assert shown["Members"] == "4"
