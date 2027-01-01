"""Who has their birthday, and what the bot does about it. Commands and the page share this."""

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, date, tzinfo

import discord

from . import calendar
from .errors import BirthdayError
from .messages import DEFAULT, compose
from .store import Birthday, Party, Store

VERIFIER_ID = "verifier"
TICK = 20
RETRY = 10 * 60
SWEEP = 3600
PATIENCE = 30 * 86400    # How long the birthday of somebody who left is kept.
PER_PAGE = 50
MOST_FOUND = 25
DISCORD_TROUBLE = (discord.HTTPException, OSError, TimeoutError)
CONNECTING = "The bot is still connecting to Discord. Try again in a moment."

# (attribute on discord.Permissions, name shown in Discord)
# Members choose their birthday themselves, so it must never make anybody staff.
STAFF_PERMISSIONS = (
    ("administrator", "Administrator"),
    ("manage_guild", "Manage Server"),
    ("manage_roles", "Manage Roles"),
    ("manage_channels", "Manage Channels"),
    ("manage_messages", "Manage Messages"),
    ("manage_threads", "Manage Threads"),
    ("manage_webhooks", "Manage Webhooks"),
    ("manage_nicknames", "Manage Nicknames"),
    ("manage_expressions", "Manage Expressions"),
    ("manage_events", "Manage Events"),
    ("kick_members", "Kick Members"),
    ("ban_members", "Ban Members"),
    ("moderate_members", "Timeout Members"),
    ("move_members", "Move Members"),
    ("mute_members", "Mute Members"),
    ("deafen_members", "Deafen Members"),
    ("view_audit_log", "View Audit Log"),
    ("mention_everyone", "Mention Everyone"),
)


@dataclass(frozen=True)
class Config:
    channel_id: int
    hour: int
    where: tzinfo | None    # None when the time zone does not exist.
    zone: str
    role_id: int
    message: str
    card: bool
    ages: bool
    ping: bool
    notify_role_id: int
    leap: str
    who: str
    need_role_id: int


@dataclass(frozen=True)
class Entry:
    """A birthday with what follows from it today."""

    birthday: Birthday
    member: discord.Member | None   # None when they left.
    on: date                        # The next celebration, which may be today.
    eligible: bool

    @property
    def turns(self) -> int | None:
        return self.on.year - self.birthday.year if self.birthday.year else None


def has_role(member, role_id: int) -> bool:
    return any(role.id == role_id for role in member.roles)


def refusal(error: Exception) -> str:
    if isinstance(error, discord.HTTPException):
        return f"error {error.status}, code {error.code}"
    return "no connection"


class BirthdayService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.stopping = False
        self._message_problem: str | None = None
        self._message_retry = 0.0
        # (member, role) -> when to try again, and what Discord said.
        self._role_trouble: dict[tuple[int, int], tuple[float, str]] = {}
        self._logged: set[str] = set()
        self._swept = 0.0
        self._ticking = asyncio.Lock()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._task: asyncio.Task | None = None

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="birthdays-background")

    async def stop(self, patience: float = 8.0):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a birthday was still being handled.")
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise BirthdayError("The plugin is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    async def _run(self):
        # setup() runs before the login on a normal start, so wait here and not there.
        await self.bot.wait_until_ready()
        while not self.stopping:
            try:
                await self.busy(self.tick())
            except Exception:
                self.log.exception("Looking after the birthdays failed. It will be tried again.")
            await asyncio.sleep(TICK)

    def retry_soon(self):
        """After a change of the settings, do not wait for the next attempt."""
        self._message_problem, self._message_retry = None, 0.0
        self._role_trouble.clear()

    def _warn(self, text: str):
        """Log a problem once rather than every few seconds."""
        if text not in self._logged:
            self._logged.add(text)
            self.log.warning("%s", text)

    # ------------------------------------------------------------------ setup

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while its members are not known yet."""
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        if guild is None or not guild.chunked or getattr(guild, "unavailable", False):
            return None
        return guild

    def _require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise BirthdayError(CONNECTING, 503)
        return self.guild

    async def config(self) -> Config:
        values = await self.settings.all()
        clock = values["time"]
        return Config(
            channel_id=values["channel_id"],
            hour=int(clock[:2]) if clock in {f"{hour:02}:00" for hour in range(24)} else 9,
            where=calendar.zone(values["timezone"]), zone=values["timezone"].strip() or "UTC",
            role_id=values["role_id"], message=values["message"].strip() or DEFAULT, card=values["style"] != "text",
            ages=values["ages"], ping=values["ping"], notify_role_id=values["notify_role_id"],
            leap="after" if values["leap"] == "after" else "before", who=values["who"],
            need_role_id=values["need_role_id"],
        )

    def _hold_up(self, guild, config: Config) -> str | None:
        """Why nobody is celebrated at the moment, or None."""
        if config.where is None:
            return "The time zone in the settings does not exist. Until you change it, nobody is celebrated."
        if config.who == "role":
            role = guild.get_role(config.need_role_id) if config.need_role_id else None
            if role is None:
                return "Choose the role members need in the settings. Until then, nobody is celebrated."
            if role.is_default():
                return "The role members need cannot be @everyone. Until you change it, nobody is celebrated."
        # Installed rather than running: reloading Verifier must not let
        # everybody who is still unverified in.
        elif config.who != "always" and VERIFIER_ID in self.bot.plugins.manifests:
            return (
                "Verifier is installed, so nobody is celebrated before you decide how to combine the two. In the "
                "settings, set \"Who is celebrated\" to members with a role and choose Verifier's verified role."
            )
        return None

    @staticmethod
    def _takes_part(member, config: Config) -> bool:
        if member is None or member.bot or member.pending:
            return False
        return config.who != "role" or has_role(member, config.need_role_id)

    @staticmethod
    def _cannot_manage(guild, role) -> str | None:
        """Why the bot can neither give nor take this role."""
        if role.managed:
            return f"@{role.name} is managed by Discord or an integration, so the bot cannot give it."
        if not guild.me.guild_permissions.manage_roles:
            return "The bot is missing the Manage Roles permission, so it cannot give or take the role for the day."
        if role >= guild.me.top_role:
            return f"Move the bot's own role above @{role.name} in Server Settings > Roles."
        return None

    def _cannot_give(self, guild, role_id: int) -> str | None:
        role = guild.get_role(role_id)
        if role is None:
            return "The role for the day no longer exists. Choose another one in the settings."
        if role.is_default():
            return "The role for the day cannot be @everyone, because everybody already has it."
        powers = [name for attribute, name in STAFF_PERMISSIONS if getattr(role.permissions, attribute)]
        if powers:
            return f"@{role.name} cannot be the role for the day because it has staff permissions: {', '.join(powers)}."
        return self._cannot_manage(guild, role)

    @staticmethod
    def _channel(guild, config: Config) -> discord.TextChannel:
        channel = guild.get_channel(config.channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise BirthdayError("The channel is not a text channel or no longer exists. Choose another one.")
        permissions = channel.permissions_for(guild.me)
        needed = [("view_channel", "View Channel"), ("send_messages", "Send Messages")]
        if config.card:
            needed.append(("embed_links", "Embed Links"))
        if missing := [name for key, name in needed if not getattr(permissions, key)]:
            raise BirthdayError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        return channel

    async def problems(self, guild, config: Config) -> list[str]:
        """What staff should know, for the page and /birthday-admin status."""
        found = []
        if hold_up := self._hold_up(guild, config):
            found.append(hold_up)
        if not config.channel_id and not config.role_id:
            found.append("Choose a channel, a role for the day, or both in the settings. Nothing happens until then.")
        if config.channel_id:
            try:
                channel = self._channel(guild, config)
            except BirthdayError as error:
                found.append(error.message)
            else:
                role = guild.get_role(config.notify_role_id) if config.notify_role_id else None
                if config.notify_role_id and role is None:
                    found.append("The role to notify no longer exists.")
                elif role and not role.mentionable and not channel.permissions_for(guild.me).mention_everyone:
                    found.append(f"@{role.name} cannot be notified. Make it mentionable, or give the bot "
                                 "Mention Everyone.")
        if config.role_id and (problem := self._cannot_give(guild, config.role_id)):
            found.append(problem)
        for _, role_id in await self.store.given():
            role = guild.get_role(role_id)
            if role_id != config.role_id and role and (problem := self._cannot_manage(guild, role)):
                found.append(f"The bot cannot take back @{role.name}. {problem}")
        if self._message_problem:
            found.append(self._message_problem)
        found += [text for _, text in self._role_trouble.values()]
        return list(dict.fromkeys(found))

    # ------------------------------------------------------------- birthdays

    async def entries(self, guild, config: Config, today: date) -> list[Entry]:
        """Every birthday, the next one first."""
        parties = await self.store.parties()
        found = []
        for birthday in await self.store.birthdays():
            member, party = guild.get_member(birthday.user_id), parties.get(birthday.user_id)
            on = calendar.next_day(birthday.day, birthday.month, today, config.leap, party and party.day)
            found.append(Entry(birthday, member, on, self._takes_part(member, config)))
        return sorted(found, key=lambda entry: (
            entry.on, entry.member.display_name.casefold() if entry.member else "", entry.birthday.user_id))

    @staticmethod
    def _today(config: Config, now: float) -> date:
        return calendar.local_day(now, config.where or UTC)

    async def set(self, member, day, month, year=None, *, staff: bool = False) -> dict:
        """Save a birthday. Returns what to tell about it."""
        guild, config = self._require_guild(), await self.config()
        if member.bot:
            raise BirthdayError("Bots have no birthday.")
        today = self._today(config, time.time())
        calendar.check(day, month, year, today)
        before = await self.store.birthday(member.id)
        if staff and before and (before.day, before.month) != (day, month):
            # Staff correct mistakes, so the new date counts even if the old one was celebrated.
            await self.store.set_party(member.id, None)
        birthday = Birthday(member.id, day, month, year)
        await self.store.save(birthday)
        party = (await self.store.parties()).get(member.id)
        on = calendar.next_day(day, month, today, config.leap, party and party.day)
        return {
            "date": calendar.written(day, month, year), "on": on, "today": on == today,
            "late": on != calendar.next_day(day, month, today, config.leap),
            "paused": self._hold_up(guild, config) is not None or not (config.channel_id or config.role_id),
            "eligible": self._takes_part(member, config), "ages": config.ages,
        }

    async def remove(self, user_id: int):
        if await self.store.birthday(user_id) is None:
            raise BirthdayError("No birthday is saved for that member.", 404)
        # When they were last celebrated stays for a while. Otherwise, entering
        # a new date every day would earn the role every day.
        await self.store.remove(user_id)

    async def show(self, member) -> Entry | None:
        guild, config = self._require_guild(), await self.config()
        entries = await self.entries(guild, config, self._today(config, time.time()))
        return next((entry for entry in entries if entry.birthday.user_id == member.id), None)

    async def upcoming(self, limit: int) -> tuple[list[Entry], Config, date]:
        """The next birthdays, as members may see them."""
        guild, config = self._require_guild(), await self.config()
        today = self._today(config, time.time())
        return [entry for entry in await self.entries(guild, config, today) if entry.eligible][:limit], config, today

    # ---------------------------------------------------------------- the day

    async def tick(self, now: float | None = None):
        guild = self.guild
        if guild is None:
            return
        now = time.time() if now is None else now
        async with self._ticking:
            config = await self.config()
            if config.where is None:
                return  # Without it, nobody knows when a day is over.
            today = self._today(config, now)
            people = []
            if self._hold_up(guild, config) is None:
                people = [entry for entry in await self.entries(guild, config, today)
                          if entry.eligible and entry.on == today]
            await self._take_roles(guild, config, people, today, now)
            await self._give_roles(guild, config, people, today, now)
            await self._congratulate(guild, config, people, today, now)
            if now - self._swept >= SWEEP:
                self._swept = now
                await self.store.forget_missing({member.id for member in guild.members}, int(now), PATIENCE)
                await self.store.forget_parties(calendar.days_later(today, -calendar.BETWEEN))

    def _waiting(self, key: tuple[int, int], now: float) -> bool:
        return key in self._role_trouble and now < self._role_trouble[key][0]

    def _role_failed(self, key: tuple[int, int], role, error: Exception, now: float):
        text = f"Discord did not let the bot change who has @{role.name} ({refusal(error)}). It will try again."
        self._role_trouble[key] = now + RETRY, text
        self._warn(text)

    async def _take_roles(self, guild, config: Config, people: list[Entry], today: date, now: float):
        """Take back what the bot gave for a day that is over, and nothing else."""
        given, celebrating = await self.store.given(), {entry.member.id for entry in people}
        # Troubles with roles that are neither given nor due are history.
        due = set(given) | {(user_id, config.role_id) for user_id in celebrating}
        self._role_trouble = {key: value for key, value in self._role_trouble.items() if key in due}
        for (user_id, role_id), day in given.items():
            if self.stopping:
                return
            if (role_id == config.role_id and day == today and user_id in celebrating) \
                    or self._waiting((user_id, role_id), now):
                continue
            member, role = guild.get_member(user_id), guild.get_role(role_id)
            if member and role and has_role(member, role_id):
                if self._cannot_manage(guild, role):
                    continue  # The page says so. It is taken once the bot can.
                try:
                    await member.remove_roles(role, reason="Birthdays: the day is over")
                except discord.NotFound:
                    pass  # The member or the role is gone.
                except DISCORD_TROUBLE as error:
                    self._role_failed((user_id, role_id), role, error, now)
                    continue
            await self.store.note_taken(user_id, role_id)
            self._role_trouble.pop((user_id, role_id), None)

    async def _give_roles(self, guild, config: Config, people: list[Entry], today: date, now: float):
        if not people or not config.role_id:
            return
        if problem := self._cannot_give(guild, config.role_id):
            self._warn(problem)
            return
        role, given = guild.get_role(config.role_id), await self.store.given()
        for entry in people:
            member, key = entry.member, (entry.member.id, role.id)
            if self.stopping:
                return
            # Staff may have taken it away again, and who had it before keeps it.
            if key in given or has_role(member, role.id) or self._waiting(key, now):
                continue
            # Before giving it, so that a crash cannot leave somebody with it for good.
            await self.store.note_given(member.id, role.id, today)
            try:
                await member.add_roles(role, reason="Birthdays: role for the day")
            except DISCORD_TROUBLE as error:
                await self.store.note_taken(member.id, role.id)
                self._role_failed(key, role, error, now)
                continue
            self._role_trouble.pop(key, None)
            party = (await self.store.parties()).get(member.id)
            if party is None or party.day != today:
                await self.store.set_party(member.id, Party(today, False))

    async def _congratulate(self, guild, config: Config, people: list[Entry], today: date, now: float):
        parties = await self.store.parties()
        waiting = [entry for entry in people if parties.get(entry.member.id) != Party(today, True)]
        if not waiting or not config.channel_id:
            self._message_problem, self._message_retry = None, 0.0
            return
        if now < max(calendar.moment(today, config.hour, config.where), self._message_retry):
            return
        try:
            channel = self._channel(guild, config)
        except BirthdayError as error:
            self._warn(f"The birthday message could not be posted. {error.message}")
            return  # The page shows it, and it is posted as soon as this is solved.
        role = guild.get_role(config.notify_role_id) if config.notify_role_id else None
        if Party(today, True) in parties.values():
            role = None  # Once a day is enough, also when somebody enters their birthday late.
        people = [(entry.member, entry.turns if config.ages else None) for entry in waiting]
        for members, options in compose(config.message, people, guild.name, card=config.card, ping=config.ping,
                                        role=role):
            if self.stopping:
                return
            # Before sending, so that trouble with the database cannot make the bot post again and again.
            for member in members:
                await self.store.set_party(member.id, Party(today, True))
            try:
                await channel.send(**options)
            except DISCORD_TROUBLE as error:
                for member in members:
                    await self.store.set_party(member.id, parties.get(member.id))
                self._message_retry = now + RETRY
                self._message_problem = (
                    f"Discord did not take the birthday message ({refusal(error)}). The bot tries again "
                    "every 10 minutes."
                )
                self._warn(self._message_problem)
                return
        self._message_problem, self._message_retry = None, 0.0

    async def test(self) -> str:
        """Post the message as if it were the bot's birthday, without notifying anybody."""
        guild, config = self._require_guild(), await self.config()
        if not config.channel_id:
            raise BirthdayError("Choose a channel in the settings first.")
        channel = self._channel(guild, config)
        ((_, options),) = compose(config.message, [(guild.me, None)], guild.name, card=config.card, ping=False)
        try:
            await channel.send(**options)
        except DISCORD_TROUBLE as error:
            raise BirthdayError(f"Discord did not take the message ({refusal(error)}).", 502) from None
        return channel.name

    # --------------------------------------------------------------- the page

    def member(self, user_id: int) -> discord.Member:
        member = self._require_guild().get_member(user_id)
        if member is None:
            raise BirthdayError("That member is not on the server.", 404)
        return member

    @staticmethod
    def _called(member, wanted: str) -> bool:
        return wanted in member.display_name.casefold() or wanted in member.name.casefold() or wanted == str(member.id)

    def find_members(self, search: str) -> list[dict]:
        wanted = search.casefold()
        found = [
            member for member in self._require_guild().members
            if not member.bot and self._called(member, wanted)
        ]
        found.sort(key=lambda member: member.display_name.casefold())
        return [{"id": str(member.id), "name": member.display_name, "username": member.name}
                for member in found[:MOST_FOUND]]

    async def overview(self, search: str = "", page: int = 1) -> dict:
        guild = self.guild
        if guild is None:
            return {"connected": False}
        config, now = await self.config(), time.time()
        today = self._today(config, now)
        entries, parties = await self.entries(guild, config, today), await self.store.parties()
        given, paused = await self.store.given(), self._hold_up(guild, config) is not None

        def describe(entry: Entry) -> dict:
            birthday = entry.birthday
            return {
                "id": str(birthday.user_id), "name": entry.member.display_name if entry.member else None,
                "day": birthday.day, "month": birthday.month, "year": birthday.year, "turns": entry.turns,
                "on": entry.on.isoformat(), "in_days": (entry.on - today).days, "eligible": entry.eligible,
            }

        wanted = search.casefold()
        found = [entry for entry in entries if not wanted or wanted == str(entry.birthday.user_id)
                 or entry.member and self._called(entry.member, wanted)]
        channel = guild.get_channel(config.channel_id) if config.channel_id else None
        role = guild.get_role(config.role_id) if config.role_id else None
        return {
            "connected": True, "problems": await self.problems(guild, config), "paused": paused,
            "today": today.isoformat(), "zone": config.zone if config.where else "UTC", "time": f"{config.hour:02}:00",
            "channel": channel.name if channel else None, "role": role.name if role else None,
            "celebrating": [] if paused else [describe(entry) | {
                "told": parties.get(entry.member.id) == Party(today, True),
                "has_role": bool(role) and (entry.member.id, role.id) in given and has_role(entry.member, role.id),
            } for entry in entries if entry.eligible and entry.on == today],
            "birthdays": [describe(entry) for entry in found[(page - 1) * PER_PAGE:page * PER_PAGE]],
            "total": len(found), "saved": len(entries), "per_page": PER_PAGE,
        }
