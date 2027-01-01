"""Counting. Events, commands and the dashboard all end up here."""

import asyncio
import functools
import time
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo

import discord

from .clock import zone
from .errors import StatsBotError
from .figures import Figures
from .report import Reports
from .roles import ActivityRoles
from .store import NOBODY, Store

VERIFIER_ID = "verifier"
TICK = 60
ROLES_EVERY = 3600
MAX_EXCLUDED = 100
KEEP = {"90": 90, "180": 180, "365": 365, "730": 730, "0": 0}


def has_role(member, role_id: int) -> bool:
    return any(role.id == role_id for role in member.roles)


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise StatsBotError("StatsBot is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


@dataclass(frozen=True)
class Config:
    """The settings, brought into range."""

    zone: tzinfo = UTC
    zone_problem: bool = False
    count_alone: bool = False
    count_deafened: bool = False
    public: bool = True
    keep_days: int = 365        # 0 for ever.
    report: str = "off"
    report_channel_id: int = 0
    report_hour: int = 9
    report_members: bool = True
    need_role_id: int = 0


class StatsService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.store = Store(plugin.ctx.db)
        self.config = Config()
        self.started = 0                    # The first day that was counted.
        self.excluded: dict[int, str] = {}  # Channels, roles and members that are left out.
        self.figures = Figures(self)
        self.roles = ActivityRoles(self)
        self.reports = Reports(self)
        self.stopping = False
        self._daily: dict[tuple, list[int]] = {}    # Counted, but not in the database yet.
        self._hourly: dict[tuple, list[int]] = {}
        self._flushing = asyncio.Lock()
        self._sampled: float | None = None
        self._members: tuple[int, int] | None = None
        self._tidied = 0
        self._roles_at = 0.0
        self._task: asyncio.Task | None = None
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()
        self.excluded = await self.store.excluded()
        await self.roles.start()
        await self.refresh()
        started = await self.store.note("started")
        if started is None:
            started = str(self.today())
            await self.store.set_note("started", started)
        self.started = int(started)

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="statsbot")

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await self.roles.stop()
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while something was still being looked up.")
        self._sample_voice()
        try:
            await self.flush()
        except Exception:
            self.log.exception("The last minute of statistics could not be saved.")

    async def _run(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                await self.tick()
            except Exception:
                self.log.exception("Updating the statistics failed. It is tried again in a minute.")
            await asyncio.sleep(TICK)

    async def refresh(self):
        """Read the settings again. Doppler's own form can change them without telling anybody."""
        raw = await self.settings.all()
        found = zone(raw["timezone"])
        self.config = Config(
            zone=found or UTC, zone_problem=found is None,
            count_alone=raw["count_alone"], count_deafened=raw["count_deafened"], public=raw["public"],
            keep_days=KEEP.get(raw["keep_days"], 365),
            report=raw["report"] if raw["report"] in ("weekly", "monthly") else "off",
            report_channel_id=raw["report_channel_id"], report_hour=max(0, min(23, raw["report_hour"])),
            report_members=raw["report_members"], need_role_id=raw["need_role_id"],
        )

    async def tick(self):
        """Once a minute."""
        await self.refresh()
        self._sample_voice()
        await self.flush()
        today = self.today()
        guild = self.guild
        if guild is not None:
            members = sum(not member.bot for member in guild.members)
            if self._members != (today, members):
                await self.store.set_members(today, members)
                self._members = (today, members)
            if time.monotonic() - self._roles_at >= ROLES_EVERY or not self._roles_at:
                self._roles_at = time.monotonic()
                self.roles.begin()
            await self.reports.post_when_due(guild)
        if self._tidied != today:
            if self.config.keep_days:
                await self.store.forget_before(today - self.config.keep_days)
            self._tidied = today

    # ------------------------------------------------------------------ basics

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while its members are not known yet."""
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        return guild if guild is not None and guild.chunked else None

    def require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise StatsBotError("The bot is still connecting to Discord. Try again in a moment.", 503)
        return self.guild

    def now(self) -> datetime:
        return datetime.now(self.config.zone)

    def today(self) -> int:
        return self.now().toordinal()

    @property
    def first_day(self) -> int:
        """The first day that there are numbers of: old ones are deleted after a while."""
        keep = self.config.keep_days
        return max(self.started, self.today() - keep) if keep else self.started

    def verifier_waits(self) -> bool:
        # Installed rather than running: reloading Verifier must not let
        # everybody who is still unverified in.
        return not self.config.need_role_id and VERIFIER_ID in self.bot.plugins.manifests

    def member(self, member_id: int):
        member = self.require_guild().get_member(member_id)
        if member is None:
            raise StatsBotError("That member is no longer here.", 404)
        return member

    def problems(self, guild) -> list[str]:
        found = ["The time zone in the settings does not exist, so UTC is used."] if self.config.zone_problem else []
        found += self.roles.problems(guild)
        if self.config.report != "off":
            found += self.reports.problems(guild)
        return list(dict.fromkeys(found))

    # --------------------------------------------------------------- counting

    def place_excluded(self, channel) -> bool:
        """Whether a channel, the channel of a thread, or their category is left out."""
        parent = getattr(channel, "parent", None) or channel
        places = (channel.id, parent.id, getattr(parent, "category_id", None))
        return any(self.excluded.get(place) == "channel" for place in places)

    def left_out(self, member) -> bool:
        """Whether nothing this member does is counted."""
        return member.bot or any(self.excluded.get(role.id) == "role" for role in member.roles)

    def hides(self, member) -> bool:
        """Whether a member does not want statistics of their own."""
        return self.excluded.get(member.id) == "member"

    def _add(self, member, channel_id: int, messages: int = 0, voice: int = 0):
        now = self.now()
        day, user_id = now.toordinal(), NOBODY if self.hides(member) else member.id
        for numbers, key in ((self._daily, (day, channel_id, user_id)), (self._hourly, (day, now.hour, channel_id))):
            entry = numbers.setdefault(key, [0, 0])
            entry[0] += messages
            entry[1] += voice

    def count_message(self, message):
        channel = message.channel
        if self.stopping or self.place_excluded(channel) or self.left_out(message.author):
            return
        # A thread belongs to its channel.
        self._add(message.author, (getattr(channel, "parent", None) or channel).id, messages=1)

    def _sample_voice(self):
        """Add the time since the last look to everybody who is in voice now."""
        now, before = time.monotonic(), self._sampled
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        self._sampled = now if guild is not None else None
        if guild is None or before is None:
            return
        # After a long pause nobody knows who was there in between.
        seconds = round(min(now - before, 2 * TICK))
        if seconds <= 0:
            return
        for channel in (*guild.voice_channels, *guild.stage_channels):
            if channel == guild.afk_channel or self.place_excluded(channel):
                continue
            people = [member for member in channel.members if self._takes_part(member)]
            if len(people) > 1 or self.config.count_alone:
                for member in people:
                    if not self.left_out(member):
                        self._add(member, channel.id, voice=seconds)

    def _takes_part(self, member) -> bool:
        voice = member.voice
        if member.bot or voice is None:
            return False
        return self.config.count_deafened or not (voice.self_deaf or voice.deaf)

    async def flush(self):
        """Write down what was counted."""
        async with self._flushing:
            for name, write in (("_daily", self.store.add_daily), ("_hourly", self.store.add_hourly)):
                numbers = getattr(self, name)
                if not numbers:
                    continue
                setattr(self, name, {})
                try:
                    await write(numbers)
                except BaseException:
                    # Keep it for the next time, next to what was counted meanwhile.
                    newer = getattr(self, name)
                    for key, (messages, voice) in numbers.items():
                        entry = newer.setdefault(key, [0, 0])
                        entry[0] += messages
                        entry[1] += voice
                    raise

    @operation
    async def came(self, member):
        await self.store.add_growth(self.today(), joins=1)

    @operation
    async def went(self, member):
        await self.store.add_growth(self.today(), leaves=1)
        await self.store.forget_given(member.id)  # Discord took the roles as well.

    # ----------------------------------------------------------- what is shown

    @operation
    async def overview(self, days: int) -> dict:
        await self.flush()
        return await self.figures.overview(self.require_guild(), days)

    @operation
    async def channel_details(self, channel, days: int) -> dict:
        await self.flush()
        return await self.figures.channel(channel, days)

    @operation
    async def member_details(self, member, days: int) -> dict:
        if member.bot:
            raise StatsBotError("Bots are not counted.")
        if self.hides(member):
            raise StatsBotError("This member does not want to have statistics.")
        await self.flush()
        return await self.figures.member(member, days)

    @operation
    async def channels(self, days: int, sort: str) -> list[dict]:
        await self.flush()
        return await self.figures.channels(self.require_guild(), days, sort)

    @operation
    async def members(self, days: int, sort: str, search: str = "") -> list[dict]:
        await self.flush()
        return await self.figures.members(self.require_guild(), days, sort, search)

    @operation
    async def top_channels(self, days: int, measure: str, show, user_id: int | None = None) -> list[dict]:
        """Only those for which `show` returns true."""
        today = self.today()
        return await self.figures.top_channels(
            self.require_guild(), today - days + 1, today, measure, user_id, show)

    @operation
    async def quiet(self, days: int) -> dict:
        await self.flush()
        return await self.figures.quiet(self.require_guild(), days)

    # ---------------------------------------------------------------- changes

    @operation
    async def exclude(self, kind: str, item_id: int):
        guild = self.require_guild()
        item = guild.get_role(item_id) if kind == "role" else guild.get_channel(item_id)
        if item is None or (kind == "role" and item.is_default()):
            raise StatsBotError(f"That {kind} does not exist or cannot be used here.", 404)
        taken = sum(other != "member" for other in self.excluded.values())
        if item_id not in self.excluded and taken >= MAX_EXCLUDED:
            raise StatsBotError(f"Up to {MAX_EXCLUDED} channels and roles can be left out.")
        await self.store.exclude(item_id, kind)
        self.excluded[item_id] = kind

    @operation
    async def include(self, item_id: int):
        if self.excluded.get(item_id) not in ("channel", "role"):
            raise StatsBotError("That is no longer on the list.", 404)
        await self.store.include(item_id)
        del self.excluded[item_id]

    @operation
    async def hide(self, member) -> bool:
        """Take a member's name off everything, also from now on. False if it is so already."""
        if self.hides(member):
            return False
        await self.store.exclude(member.id, "member")
        self.excluded[member.id] = "member"
        await self._anonymous(member.id)
        self.roles.begin()
        return True

    @operation
    async def unhide(self, member) -> bool:
        if not self.hides(member):
            return False
        await self.store.include(member.id)
        del self.excluded[member.id]
        return True

    @operation
    async def forget(self, user_id: int):
        """Take a member's name off everything so far. They are counted again from now on."""
        await self._anonymous(user_id)
        self.roles.begin()

    async def _anonymous(self, user_id: int):
        # What is still waiting to be written has their name as well.
        await self.flush()
        await self.store.make_anonymous(user_id)

    @operation
    async def start_over(self):
        async with self._flushing:
            self._daily, self._hourly = {}, {}
            await self.store.start_over()
            self.started = self.today()
            self._members = None
            await self.store.set_note("started", str(self.started))
        self.roles.begin()

    @operation
    async def set_rule(self, role_id: int, kind: str, amount: int, days: int):
        await self.roles.set_rule(self.require_guild(), role_id, kind, amount, days)

    @operation
    async def remove_rule(self, role_id: int):
        await self.roles.remove_rule(role_id)

    @operation
    async def post_report(self) -> str:
        """Post the newest report now. Returns the channel's name."""
        await self.refresh()
        return await self.reports.post(self.require_guild())

    async def settings_changed(self):
        await self.refresh()
        self._tidied = 0
        self.roles.begin()
