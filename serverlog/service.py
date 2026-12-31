"""What is logged, and getting it into the log channel. Events and commands both end up here."""

import asyncio
import functools
import time
from collections import deque
from datetime import datetime

import aiohttp
import discord
from discord import AuditLogAction

from . import changes
from .audit import AuditTrail, moves_roles, touches

MAX_QUEUE = 500
MAX_EMBEDS = 10
MAX_DESCRIPTION = 3000
# Discord allows 6000 characters in the embeds of one message together.
MAX_MESSAGE = 5500

GREEN = discord.Colour(0x57F287)
RED = discord.Colour(0xED4245)
BLUE = discord.Colour(0x5865F2)
YELLOW = discord.Colour(0xFEE75C)

LOGGED = (
    ("log_joins", "members joining"),
    ("log_leaves", "members leaving"),
    ("log_member_roles", "members' roles"),
    ("log_names", "members' names"),
    ("log_roles", "server roles"),
    ("log_channels", "channels"),
    ("log_voice", "voice channels"),
)
NEEDED = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("embed_links", "Embed Links"),
)
OVERWRITE_ACTIONS = (
    AuditLogAction.overwrite_create, AuditLogAction.overwrite_update, AuditLogAction.overwrite_delete,
)


class ServerLogError(Exception):
    """An expected failure. The message is shown to whoever asked."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def compose(title: str, colour: discord.Colour, lines: list[str], when: datetime, subject_id: int) -> discord.Embed:
    """One log entry. Lines that do not fit are left out whole, so that no formatting is cut in half."""
    kept, length = [], 0
    for line in lines:
        length += len(line) + 1
        if length > MAX_DESCRIPTION:
            kept.append(f"… and {len(lines) - len(kept)} more")
            break
        kept.append(line)
    embed = discord.Embed(title=title, colour=colour, description="\n".join(kept), timestamp=when)
    return embed.set_footer(text=f"ID: {subject_id}")


def tracked(method):
    """Ignore events once the plugin is stopping, and let teardown wait for those being written up."""

    @functools.wraps(method)
    async def wrapper(self, *args):
        if self.stopping:
            return
        self._running += 1
        self._idle.clear()
        try:
            await method(self, *args)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


class ServerLogService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.trail = AuditTrail()
        self.stopping = False
        self.gather = 1.0  # Seconds in which entries are collected into one message.
        self.retry = 5.0  # Seconds before the first new attempt when Discord does not answer.
        self.problem: str | None = None  # Why the last message did not arrive.
        self._queue: deque[discord.Embed] = deque()
        self._dropped = 0
        self._wake = asyncio.Event()
        self._finish = asyncio.Event()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._category_edits: dict[int, float] = {}

    async def stop(self):
        self.stopping = True
        self.trail.close()
        try:
            await asyncio.wait_for(self._idle.wait(), 5)
        except TimeoutError:
            self.log.warning("Stopped while changes were still being written up.")
        self._finish.set()
        self._wake.set()

    # ---------------------------------------------------------------- writing

    async def _wanted(self, option: str) -> dict | None:
        """The settings, or None when this is not logged."""
        settings = await self.settings.all()
        return settings if settings[option] and settings["log_channel_id"] else None

    def _write(self, title, colour, lines, when, subject_id, entry=None):
        if entry is not None:
            if entry.user_id == subject_id:
                pass  # Somebody who changed their own nickname, for example.
            elif entry.user is not None:
                lines.append(f"**By:** {changes.person(entry.user)}")
            elif entry.user_id:
                lines.append(f"**By:** <@{entry.user_id}>")
            if entry.reason:
                lines.append(f"**Reason:** {changes.plain(entry.reason, 512)}")
        if len(self._queue) >= MAX_QUEUE:
            self._queue.popleft()
            self._dropped += 1
        self._queue.append(compose(title, colour, lines, when, subject_id))
        self._wake.set()

    @staticmethod
    def _skipped(settings: dict, entry) -> bool:
        """Whether a bot made this change and those are left out."""
        return bool(
            not settings["log_bot_changes"] and entry is not None and entry.user is not None and entry.user.bot
        )

    # ---------------------------------------------------------------- members

    @tracked
    async def member_joined(self, member):
        when = discord.utils.utcnow()
        if not await self._wanted("log_joins"):
            return
        lines = [changes.person(member), f"**Account created:** {changes.moment(member.created_at)}"]
        entry = await self.trail.find({AuditLogAction.bot_add}, member.id) if member.bot else None
        self._write("Bot added" if member.bot else "Member joined", GREEN, lines, when, member.id, entry)

    @tracked
    async def member_left(self, user):
        when = discord.utils.utcnow()
        if not await self._wanted("log_leaves"):
            return
        lines = [changes.person(user)]
        if isinstance(user, discord.User):
            lines.append("They joined before the bot started and were not loaded yet, so no more is known.")
        else:
            lines += [
                f"**Joined:** {changes.moment(user.joined_at)}", f"**Roles:** {changes.role_list(user.roles)}"
            ]
        entry = await self.trail.find({AuditLogAction.kick, AuditLogAction.ban}, user.id)
        title = f"{'Bot' if user.bot else 'Member'} left"
        if entry is not None:
            title = "Member banned" if entry.action is AuditLogAction.ban else "Member kicked"
        self._write(title, RED, lines, when, user.id, entry)

    @tracked
    async def member_changed(self, before, after):
        await asyncio.gather(self._roles_moved(before, after), self._nickname_changed(before, after))

    async def _roles_moved(self, before, after):
        when = discord.utils.utcnow()
        old, new = set(before.roles), set(after.roles)
        added, removed = new - old, old - new
        if not added and not removed:
            return
        settings = await self._wanted("log_member_roles")
        if not settings:
            return
        lines = [changes.person(after)]
        if added:
            lines.append(f"**Added:** {changes.role_list(added)}")
        if removed:
            lines.append(f"**Removed:** {changes.role_list(removed)}")
        matches = moves_roles({role.id for role in added}, {role.id for role in removed})
        entry = await self.trail.find({AuditLogAction.member_role_update}, after.id, matches)
        if not self._skipped(settings, entry):
            self._write("Member roles changed", BLUE, lines, when, after.id, entry)

    async def _nickname_changed(self, before, after):
        when = discord.utils.utcnow()
        if before.nick == after.nick:
            return
        # Written before anything is awaited, as discord.py keeps updating `after`.
        lines = [
            changes.person(after), f"**Nickname:** {changes.plain(before.nick)} → {changes.plain(after.nick)}"
        ]
        settings = await self._wanted("log_names")
        if not settings:
            return
        entry = await self.trail.find({AuditLogAction.member_update}, after.id, touches("nick"))
        if not self._skipped(settings, entry):
            self._write("Nickname changed", BLUE, lines, when, after.id, entry)

    @tracked
    async def user_changed(self, before, after):
        lines = []
        if before.global_name != after.global_name:
            lines.append(
                f"**Display name:** {changes.plain(before.global_name)} → {changes.plain(after.global_name)}"
            )
        if before.name != after.name:
            lines.append(f"**Username:** {changes.plain(before.name)} → {changes.plain(after.name)}")
        if lines and await self._wanted("log_names"):
            when = discord.utils.utcnow()
            self._write("Name changed", BLUE, [changes.person(after), *lines], when, after.id)

    # ------------------------------------------------------------------ roles

    @tracked
    async def role_created(self, role):
        await self._role_came_or_went(role, "Role created", GREEN, AuditLogAction.role_create)

    @tracked
    async def role_deleted(self, role):
        await self._role_came_or_went(role, "Role deleted", RED, AuditLogAction.role_delete)

    async def _role_came_or_went(self, role, title, colour, action):
        when = discord.utils.utcnow()
        settings = await self._wanted("log_roles")
        if not settings:
            return
        entry = await self.trail.find({action}, role.id)
        if not self._skipped(settings, entry):
            self._write(title, colour, [changes.role_name(role)], when, role.id, entry)

    @tracked
    async def role_changed(self, before, after):
        when = discord.utils.utcnow()
        lines = changes.role_changes(before, after)
        settings = await self._wanted("log_roles") if lines else None
        if not settings:
            return
        lines.insert(0, changes.role_name(after))
        entry = await self.trail.find(
            {AuditLogAction.role_update}, after.id, touches(*changes.ROLE_ATTRIBUTES)
        )
        if not self._skipped(settings, entry):
            self._write("Role changed", YELLOW, lines, when, after.id, entry)

    # --------------------------------------------------------------- channels

    @staticmethod
    def _left_out(settings: dict, *channels) -> bool:
        """Whether a channel is, or was, in the category to leave out."""
        ignored = settings["ignored_category_id"]
        return bool(ignored) and any(ignored == channel.category_id for channel in channels)

    @tracked
    async def channel_created(self, channel):
        await self._channel_came_or_went(channel, "created", GREEN, AuditLogAction.channel_create)

    @tracked
    async def channel_deleted(self, channel):
        await self._channel_came_or_went(channel, "deleted", RED, AuditLogAction.channel_delete)

    async def _channel_came_or_went(self, channel, what, colour, action):
        when = discord.utils.utcnow()
        settings = await self._wanted("log_channels")
        if not settings or self._left_out(settings, channel):
            return
        lines = [changes.channel_name(channel)]
        if channel.category_id is not None:
            lines.append(f"**Category:** {changes.category_name(channel)}")
        entry = await self.trail.find({action}, channel.id)
        if not self._skipped(settings, entry):
            self._write(f"{changes.channel_kind(channel)} {what}", colour, lines, when, channel.id, entry)

    @tracked
    async def channel_changed(self, before, after):
        when = discord.utils.utcnow()
        details = changes.channel_changes(before, after)
        permissions = changes.overwrite_changes(before, after)
        if permissions and after.type is discord.ChannelType.category:
            self._category_edits[after.id] = time.monotonic()
        settings = await self._wanted("log_channels") if details or permissions else None
        if not settings or self._left_out(settings, before, after):
            return

        def matches(entry) -> bool:
            if entry.action in OVERWRITE_ACTIONS:
                return bool(permissions)
            return touches("name", "type", "parent_id", "topic", "nsfw", "slowmode_delay", "bitrate", "user_limit",
                           "overwrites")(entry)

        entry = await self.trail.find({AuditLogAction.channel_update, *OVERWRITE_ACTIONS}, after.id, matches)
        if self._skipped(settings, entry):
            return
        if entry is None and permissions and self._follows_category(after):
            permissions = []
        if not details and not permissions:
            return
        lines = [changes.channel_name(after), *details]
        if permissions:
            lines += ["**Permissions:**", *permissions]
        self._write(f"{changes.channel_kind(after)} changed", YELLOW, lines, when, after.id, entry)

    def _follows_category(self, channel) -> bool:
        """Whether these permissions only came along with a change to the category, which is logged itself."""
        changed = self._category_edits.get(channel.category_id)
        return (
            changed is not None and time.monotonic() - changed < self.trail.memory
            and channel.category is not None and channel.overwrites == channel.category.overwrites
        )

    # ------------------------------------------------------------------ voice

    @tracked
    async def voice_changed(self, member, before, after):
        when = discord.utils.utcnow()
        old, new = before.channel, after.channel
        if old == new:
            return  # Muted, or started a stream, for example.
        settings = await self._wanted("log_voice")
        channels = [channel for channel in (old, new) if channel is not None]
        if not settings or all(self._left_out(settings, channel) for channel in channels):
            return
        # Discord's audit log does not say which member was moved or disconnected, so neither does this.
        names = " → ".join(changes.channel_name(channel) for channel in channels)
        title, colour = "Voice channel switched", BLUE
        if len(channels) == 1:
            title, colour = ("Voice channel joined", GREEN) if new else ("Voice channel left", RED)
        self._write(title, colour, [changes.person(member), f"**Channel:** {names}"], when, member.id)

    # ---------------------------------------------------------------- sending

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves."""
        return self.bot.guilds[0] if self.bot.guilds else None

    @staticmethod
    def _channel_problem(guild, channel_id: int) -> str | None:
        """Why nothing can be sent to the log channel, or None."""
        if not channel_id:
            return "Nothing is logged yet. Choose a log channel in Server Log's settings on the dashboard."
        channel = guild.get_channel(channel_id)
        if channel is None:
            return "The log channel no longer exists, or the bot cannot see it. Choose another one in the settings."
        if not isinstance(channel, discord.TextChannel):
            return "The log channel must be a normal text channel. Choose another one in the settings."
        allowed = channel.permissions_for(guild.me)
        missing = [name for attribute, name in NEEDED if not getattr(allowed, attribute)]
        if missing:
            return f"The bot is missing these permissions in #{channel.name}: {', '.join(missing)}."
        return None

    async def _send(self, embeds: list[discord.Embed]):
        """Send, or raise ServerLogError when trying again would not help."""
        guild = self.guild
        channel_id = await self.settings.get("log_channel_id")
        if problem := self._channel_problem(guild, channel_id):
            raise ServerLogError(problem)
        try:
            await guild.get_channel(channel_id).send(
                embeds=embeds, allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.Forbidden as error:
            raise ServerLogError("Discord did not allow the bot to write in the log channel.") from error
        except discord.NotFound as error:
            raise ServerLogError("The log channel no longer exists.") from error
        except discord.HTTPException as error:
            if error.status >= 500 or error.status == 429:
                raise
            raise ServerLogError(f"Discord refused a message (error {error.code}).") from error

    def _next_message(self) -> list[discord.Embed]:
        """The oldest entries that fit in one message. They stay queued until they were sent."""
        batch, length = [], 0
        if self._dropped:
            batch.append(discord.Embed(
                title="Some changes are missing here", colour=YELLOW, timestamp=discord.utils.utcnow(),
                description=f"{self._dropped} older entries were left out, because too much happened at once or "
                            "Discord could not be reached.",
            ))
            length = len(batch[0])
        for embed in self._queue:
            length += len(embed)
            if len(batch) == MAX_EMBEDS or batch and length > MAX_MESSAGE:
                break
            batch.append(embed)
        return batch

    def _note_problem(self, problem: str | None):
        if problem and problem != self.problem:
            self.log.warning("Changes are not being logged: %s", problem)
        self.problem = problem

    async def _deliver(self) -> bool:
        """Send one message. False when Discord does not answer and it has to be tried again."""
        dropped, batch = self._dropped, self._next_message()
        try:
            await self._send(batch)
            self._note_problem(None)
        except ServerLogError as error:
            self._note_problem(error.message)
        except (discord.HTTPException, aiohttp.ClientError, OSError):
            self._note_problem("Discord could not be reached. It will be tried again.")
            return False
        except Exception:
            self.log.exception("Sending log entries failed.")
            self.problem = "Something went wrong. The details are in the bot's log."
        # By identity: more may have been added, or dropped, in the meantime.
        self._dropped -= dropped
        sent = {id(embed) for embed in batch}
        self._queue = deque(embed for embed in self._queue if id(embed) not in sent)
        return True

    async def run(self):
        """The background task that sends what is queued."""
        await self.bot.wait_until_ready()
        delay = self.retry
        while True:
            if not self._queue:
                if self._finish.is_set():
                    return
                self._wake.clear()
                await self._wake.wait()
                continue
            await self._pause(self.gather)
            if await self._deliver():
                delay = self.retry
            elif self._finish.is_set():
                self.log.warning("Stopped with %s log entries that could not be sent.", len(self._queue))
                return
            else:
                await self._pause(delay)
                delay = min(delay * 2, 300)

    async def _pause(self, seconds: float):
        """Sleep, but not past the moment the plugin has to finish."""
        try:
            await asyncio.wait_for(self._finish.wait(), seconds)
        except TimeoutError:
            pass

    # --------------------------------------------------------------- commands

    def _require_guild(self) -> discord.Guild:
        if self.stopping:
            raise ServerLogError("Server Log is restarting. Try again in a moment.")
        if not self.bot.is_ready() or self.guild is None:
            raise ServerLogError("The bot is still connecting to Discord. Try again in a moment.")
        return self.guild

    async def status(self) -> str:
        guild = self._require_guild()
        settings = await self.settings.all()
        channel = guild.get_channel(settings["log_channel_id"])
        on = [name for option, name in LOGGED if settings[option]]
        off = [name for option, name in LOGGED if not settings[option]]
        lines = [
            f"**Log channel:** {channel.mention if channel else 'none'}",
            f"**Logged:** {', '.join(on) or 'nothing'}",
        ]
        if off:
            lines.append(f"**Not logged:** {', '.join(off)}")
        if not settings["log_bot_changes"]:
            lines.append("**Left out:** role, nickname and channel changes made by bots")
        if settings["ignored_category_id"]:
            category = guild.get_channel(settings["ignored_category_id"])
            name = changes.plain(category.name) if category else "a category that no longer exists"
            lines.append(f"**Left out:** channels in {name}")

        problem = self._channel_problem(guild, settings["log_channel_id"])
        if problem:
            lines.append(f"⚠️ {problem}")
        else:
            if channel.permissions_for(guild.default_role).view_channel:
                lines.append("⚠️ Everyone can see the log channel. It may name private channels and roles.")
            if self.problem:
                lines.append(f"⚠️ The last message did not arrive: {self.problem}")
        if not guild.me.guild_permissions.view_audit_log:
            lines.append(
                "⚠️ The bot is missing the View Audit Log permission. Without it, the log cannot say who made a "
                "change, and kicks and bans look like members leaving."
            )
        return "\n".join(lines)

    async def test(self, user) -> str:
        self._require_guild()
        embed = compose(
            "Test entry", BLUE, [f"**By:** {changes.person(user)}"], discord.utils.utcnow(), user.id
        )
        try:
            await self._send([embed])
        except ServerLogError as error:
            self.problem = error.message
            raise
        except (discord.HTTPException, aiohttp.ClientError, OSError) as error:
            raise ServerLogError("Discord could not be reached. Try again in a moment.") from error
        self.problem = None
        return f"✅ Sent a test entry to <#{await self.settings.get('log_channel_id')}>."
