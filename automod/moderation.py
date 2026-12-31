"""Warnings and punishments. Commands, filters and the dashboard all end up here, so they share one history."""

import asyncio
import time
import weakref
from dataclasses import dataclass
from datetime import timedelta

import discord

from . import config as settings_config
from .config import MAX_TIMEOUT_MINUTES, Config
from .durations import describe
from .errors import ModerationError, Work, tracked
from .store import Store

MAX_REASON = 400
MAX_AUDIT_REASON = 512  # Discord's own limit.
LONGEST_TIMEOUT = MAX_TIMEOUT_MINUTES * 60
RENEW_AHEAD = 86400  # Longer mutes are renewed this long before Discord ends them.
RETRY_AFTER = 3600
MAX_DUE = 20  # Punishments ended per round, so that Discord does not slow the bot down.
CLEAN_EVERY = 3600
MESSAGE_SECONDS = 604800  # Discord deletes at most a week of messages with a ban.

ORANGE, RED, GREEN = discord.Colour.orange(), discord.Colour(0xED4245), discord.Colour(0x57F287)
# Action: (icon, what happened, colour, what the member is told)
ACTIONS = {
    "warn": ("⚠️", "Warned", ORANGE, "You were warned"),
    "mute": ("🔇", "Muted", ORANGE, "You were muted"),
    "unmute": ("🔊", "Unmuted", GREEN, "You are no longer muted"),
    "kick": ("👢", "Kicked", RED, "You were kicked"),
    "ban": ("🔨", "Banned", RED, "You were banned"),
    "unban": ("🕊️", "Unbanned", GREEN, None),
}
PERMISSIONS = {
    "mute": ("moderate_members", "Timeout Members"), "unmute": ("moderate_members", "Timeout Members"),
    "kick": ("kick_members", "Kick Members"), "ban": ("ban_members", "Ban Members"),
    "unban": ("ban_members", "Ban Members"),
}
PUNISHMENTS = ("warn", "mute", "kick", "ban")


@dataclass(frozen=True)
class Actor:
    """Who decided. `member` is set for people in Discord, whose rank then counts."""

    id: int
    name: str
    member: object = None
    automatic: bool = False


DASHBOARD = Actor(0, "Dashboard")
AUTOMATIC = Actor(0, "Automatic", automatic=True)


def plain(text, most: int = 1000) -> str:
    """Text from people, without formatting."""
    return discord.utils.escape_markdown(str(text)[:most])


def name_of(user) -> str:
    return str(getattr(user, "name", None) or user.display_name)[:100]


def when(timestamp: int | None) -> str:
    return "until somebody ends it" if timestamp is None else f"until <t:{timestamp}:f>"


class Moderation:
    def __init__(self, plugin, store: Store):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.store = store
        self.work = Work()
        self.missing: set[str] = set()  # Commands left to another plugin.
        self.pause = 30.0  # Seconds between two rounds of the background task.
        self._locks = weakref.WeakValueDictionary()
        self._reported: set[str] = set()
        self._cleaned = 0.0
        self._keeps_copies = False

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None before it is connected."""
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise ModerationError("The bot is still connecting to Discord. Try again in a moment.", 503)
        return self.guild

    async def config(self) -> Config:
        return await settings_config.read(self.settings)

    def lock(self, user_id: int) -> asyncio.Lock:
        """Two decisions about the same member happen one after the other."""
        lock = self._locks.get(user_id)
        if lock is None:
            lock = self._locks[user_id] = asyncio.Lock()
        return lock

    def warn_once(self, problem: str):
        """Log a problem that every message would run into only once."""
        if problem not in self._reported:
            self._reported.add(problem)
            self.log.warning("%s", problem)

    # ---------------------------------------------------------------- deciding

    @staticmethod
    def is_immune(member, config: Config) -> bool:
        return any(role.id in config.immune for role in getattr(member, "roles", ()))

    def _check(self, action: str, user, member, actor: Actor, config: Config):
        """Raise when this may not or cannot be done, before anybody is told about it."""
        guild = self.require_guild()
        if action in PERMISSIONS:
            attribute, permission = PERMISSIONS[action]
            if not getattr(guild.me.guild_permissions, attribute):
                raise ModerationError(f"The bot is missing the {permission} permission.")
        if action not in PUNISHMENTS:
            return
        if user.id == guild.me.id:
            raise ModerationError("The bot cannot do that to itself.")
        if user.id == guild.owner_id:
            raise ModerationError("The owner of the server cannot be punished.")
        if user.id == actor.id:
            raise ModerationError("You cannot do that to yourself.")
        if member is None:
            if action != "ban":
                raise ModerationError("They are not on this server.")
            return
        if action == "warn" and member.bot:
            raise ModerationError("Bots cannot be warned.")
        if self.is_immune(member, config):
            raise ModerationError("They have an immune role. Those are chosen in the settings.")
        if actor.member is not None and actor.id != guild.owner_id and member.top_role >= actor.member.top_role:
            raise ModerationError("Their highest role is not below yours.")
        if action == "warn":
            return
        if member.top_role >= guild.me.top_role:
            raise ModerationError("Their highest role is not below the bot's role.")
        if action == "mute" and member.guild_permissions.administrator:
            raise ModerationError("Discord does not allow muting administrators.")

    @staticmethod
    async def _ask_discord(call, permission: str):
        """Await a request, and turn its failure into something to read."""
        try:
            await call
        except discord.Forbidden as error:
            raise ModerationError(
                f"Discord refused. The bot needs {permission}, and its role must be above theirs."
            ) from error
        except discord.NotFound as error:
            raise ModerationError("They are not here any more.", 404) from error
        except discord.HTTPException as error:
            raise ModerationError(f"Discord reported an error ({error.status}). Try again in a moment.", 502) from error

    async def _tell(self, user, action: str, reason: str, ends_at: int | None) -> bool:
        """Send a private message. Many people do not accept them."""
        told = ACTIONS[action][3]
        lines = [f"{told} on **{plain(self.guild.name, 100)}**."]
        if action in ("mute", "ban") and ends_at:
            lines.append(f"**Ends:** <t:{ends_at}:f>")
        if reason:
            lines.append(f"**Reason:** {plain(reason)}")
        try:
            await user.send("\n".join(lines), allowed_mentions=discord.AllowedMentions.none())
        except (discord.HTTPException, AttributeError):
            return False
        return True

    # ------------------------------------------------------------------ acting

    @tracked
    async def act(self, action: str, user, actor: Actor, reason: str = "", seconds=None, delete_seconds=0) -> str:
        """Do one thing to one member, and describe it."""
        config = await self.config()
        async with self.lock(user.id):
            case_id, ends_at, told = await self._act(action, user, actor, reason, config, seconds, delete_seconds)
            lines = [f"✅ {ACTIONS[action][1]} **{plain(name_of(user))}**"]
            if action in ("mute", "ban"):
                lines[0] += f" {when(ends_at)}"
            lines[0] += f". Entry #{case_id}."
            if told is False:
                lines.append("They could not be told, because they do not accept private messages.")
            if action == "warn":
                lines += await self._escalate(user, config)
        return "\n".join(lines)

    async def _act(self, action, user, actor, reason, config, seconds=None, delete_seconds=0):
        """The entry's number, when it ends, and whether the member was told. The caller holds the lock."""
        guild = self.require_guild()
        member = guild.get_member(user.id)
        self._check(action, user, member, actor, config)
        reason = " ".join(reason.split())[:MAX_REASON]
        now = int(time.time())
        ends_at = now + seconds if seconds else None
        audit = f"{actor.name}: {reason or 'no reason given'}"[:MAX_AUDIT_REASON]
        tell = config.dm_member and member is not None and not member.bot and ACTIONS[action][3] is not None
        told = None
        if tell and action in ("kick", "ban"):  # Afterwards, the bot cannot reach them any more.
            told = await self._tell(member, action, reason, ends_at)

        if action == "mute":
            await self._mute(member, ends_at, now, audit)
        elif action == "unmute":
            await self._unmute(user, member, now, audit)
        elif action == "kick":
            await self._ask_discord(guild.kick(user, reason=audit), "Kick Members")
        elif action == "ban":
            await self._ask_discord(
                guild.ban(user, reason=audit, delete_message_seconds=min(delete_seconds, MESSAGE_SECONDS)),
                "Ban Members",
            )
            if ends_at:
                await self.store.start(user.id, "ban", name_of(user), ends_at, None)
            else:
                await self.store.end(user.id, "ban")
        elif action == "unban":
            try:
                await self._ask_discord(guild.unban(user, reason=audit), "Ban Members")
            except ModerationError as error:
                if error.status == 404:
                    await self.store.end(user.id, "ban")
                    raise ModerationError("They are not banned.", 404) from error
                raise
            await self.store.end(user.id, "ban")

        if tell and told is None:
            told = await self._tell(member, action, reason, ends_at)
        case_id = await self.store.add_case(
            user.id, name_of(user), action, reason, actor.id, actor.name[:100], actor.automatic, ends_at
        )
        await self._report(case_id, action, user, actor, reason, ends_at, config)
        return case_id, ends_at, told

    async def _mute(self, member, ends_at, now, audit):
        """Discord mutes for at most 28 days. Longer mutes are renewed in the background."""
        seconds = min((ends_at or now + LONGEST_TIMEOUT) - now, LONGEST_TIMEOUT)
        long = ends_at is None or ends_at - now > LONGEST_TIMEOUT
        if seconds == LONGEST_TIMEOUT:
            seconds -= 60  # Discord refuses a moment more than its limit, and clocks differ.
        await self._ask_discord(member.timeout(timedelta(seconds=seconds), reason=audit), "Timeout Members")
        if long:
            await self.store.start(member.id, "mute", name_of(member), ends_at, now + seconds)
        else:
            await self.store.end(member.id, "mute")

    async def _unmute(self, user, member, now, audit):
        kept = any(item["kind"] == "mute" for item in await self.store.running(user.id))
        muted = member is not None and member.is_timed_out()
        if not kept and not muted:
            raise ModerationError("They are not muted." if member else "They are not on this server.", 404)
        if muted:
            await self._ask_discord(member.timeout(None, reason=audit), "Timeout Members")
        await self.store.end(user.id, "mute")

    # ---------------------------------------------------------- repeat offenders

    async def automatic_warning(self, user, reason: str, config: Config) -> list[str]:
        """A warning from a filter, and what it leads to. Filters report it themselves."""
        async with self.lock(user.id):
            number = await self.store.add_case(user.id, name_of(user), "warn", reason, 0, AUTOMATIC.name, True)
            return [f"Warned (entry #{number})", *await self._escalate(user, config)]

    async def _escalate(self, user, config: Config) -> list[str]:
        """Punish repeat offenders with the hardest step they have reached."""
        lines = []
        member = self.guild.get_member(user.id)
        for step in config.steps:
            if not step.count or (member is None and step.action != "ban"):
                continue
            # A mute that staff gave may be longer, so it is left alone.
            if step.action == "mute" and member.is_timed_out():
                continue
            count = await self.store.warnings_since(user.id, time.time() - step.window, step.action)
            if count < step.count:
                continue
            reason = f"{count} {'warning' if count == 1 else 'warnings'} within {describe(step.window)}"
            try:
                _, ends_at, _ = await self._act(step.action, user, AUTOMATIC, reason, config, step.seconds)
            except ModerationError as error:
                self.warn_once(f"A repeat offender could not be punished ({step.action}): {error.message}")
                lines.append(f"⚠️ Should be {ACTIONS[step.action][1].lower()} for {reason}, but: {error.message}")
                continue  # The next step is milder, and may still work.
            until = f" {when(ends_at)}" if step.action != "kick" else ""
            lines.append(f"{ACTIONS[step.action][1]}{until}: {reason}")
            break
        return lines

    # ------------------------------------------------------------- the log channel

    async def _report(self, case_id, action, user, actor: Actor, reason, ends_at, config: Config):
        icon, title, colour, _ = ACTIONS[action]
        embed = discord.Embed(title=f"{icon} {title}", colour=colour, timestamp=discord.utils.utcnow())
        embed.add_field(name="Member", value=f"<@{user.id}> {plain(name_of(user))} (`{user.id}`)", inline=False)
        embed.add_field(name="By", value=f"<@{actor.id}>" if actor.id else actor.name)
        if action in ("mute", "ban"):
            embed.add_field(name="Ends", value=f"<t:{ends_at}:f>" if ends_at else "When somebody ends it")
        embed.add_field(name="Reason", value=plain(reason) or "None given", inline=False)
        embed.set_footer(text=f"Entry #{case_id}")
        await self.post(config.log_channel_id, embed)

    async def note(self, title: str, actor: Actor, text: str):
        """Tell the log channel about something that is not part of a member's history."""
        config = await self.config()
        embed = discord.Embed(title=title, colour=ORANGE, description=text, timestamp=discord.utils.utcnow())
        embed.add_field(name="By", value=f"<@{actor.id}>" if actor.id else actor.name)
        await self.post(config.log_channel_id, embed)

    async def post(self, channel_id: int, embed: discord.Embed, file: discord.File | None = None):
        if not channel_id:
            return
        channel = self.guild and self.guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            self.warn_once("The log channel no longer exists or is not a text channel.")
            return
        options = {"file": file} if file else {}
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none(), **options)
        except discord.Forbidden:
            self.warn_once(
                "Cannot write to the log channel: View Channel, Send Messages, Embed Links or Attach Files is missing."
            )
        except discord.HTTPException as error:
            self.log.warning("Discord could not post to the log channel: %s", error)

    # -------------------------------------------------------------------- history

    @tracked
    async def remove_case(self, case_id: int, actor: Actor) -> str:
        case = await self.store.case(case_id)
        if case is None:
            raise ModerationError("That entry does not exist.", 404)
        if actor.id and actor.id == case["user_id"]:
            raise ModerationError("You cannot change your own history.")
        await self.store.delete_case(case_id)
        await self.note(
            "🗑️ Entry removed", actor,
            f"#{case_id} · {ACTIONS[case['action']][1]} · <@{case['user_id']}> {plain(case['user_name'])}",
        )
        return f"✅ Removed entry #{case_id} of **{plain(case['user_name'])}**. A mute or ban that is running goes on."

    @tracked
    async def forget(self, user_id: int, actor: Actor) -> str:
        if actor.id and actor.id == user_id:
            raise ModerationError("You cannot change your own history.")
        cases, copies = await self.store.forget(user_id)
        if not cases and not copies:
            raise ModerationError("Nothing is stored about them.", 404)
        text = f"{cases} {'entry' if cases == 1 else 'entries'} and {copies} saved " \
               f"{'message' if copies == 1 else 'messages'}"
        await self.note("🗑️ History cleared", actor, f"<@{user_id}>: {text}")
        return f"✅ Deleted {text} of <@{user_id}>. A mute or ban that is running goes on."

    @tracked
    async def history(self, user) -> str:
        """The history of a member, for a command."""
        cases = await self.store.cases(user.id, 15)
        count = await self.store.count(user.id)
        running = await self.store.running(user.id)
        if not cases and not running:
            return f"**{plain(name_of(user))}** has no history."
        total = sum(count.values())
        lines = [f"**{plain(name_of(user))}:** {total} {'entry' if total == 1 else 'entries'}, "
                 f"{count.get('warn', 0)} of them warnings"]
        for item in running:
            lines.append(f"{'Banned' if item['kind'] == 'ban' else 'Muted'} {when(item['ends_at'])}")
        length = sum(map(len, lines))
        for number, case in enumerate(cases):
            icon, title, _, _ = ACTIONS[case["action"]]
            who = case["by_name"] if not case["by_id"] else f"<@{case['by_id']}>"
            reason = f": {plain(case['reason'], 150)}" if case["reason"] else ""
            line = f"{icon} `#{case['id']}` <t:{case['created_at']}:d> {title} by {who}{reason}"
            length += len(line) + 1
            if length > 1900:
                lines.append(f"… and {total - number} older")
                break
            lines.append(line)
        else:
            if total > len(cases):
                lines.append(f"… and {total - len(cases)} older")
        return "\n".join(lines)

    # ------------------------------------------------------------- the background

    async def run(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                await self.round()
            except ModerationError:
                pass  # Stopping, or the connection was lost.
            except Exception:
                self.log.exception("Ending mutes and bans failed. It will be tried again.")
            await asyncio.sleep(self.pause)

    @tracked
    async def round(self):
        """End what is over, renew long mutes and delete what is too old."""
        if self.guild is None:
            return
        now, config = time.time(), await self.config()
        for item in await self.store.due(now, RENEW_AHEAD, MAX_DUE):
            async with self.lock(item["user_id"]):
                # It may have changed while waiting.
                if item not in await self.store.running(item["user_id"]):
                    continue
                try:
                    await (self._end_ban if item["kind"] == "ban" else self._renew)(item, int(now), config)
                except ModerationError as error:
                    self.warn_once(f"A {item['kind']} could not be ended or renewed: {error.message}")
                    await self.store.retry(item["user_id"], item["kind"], now + RETRY_AFTER)
        turned_off = self._keeps_copies and not config.log_messages
        if turned_off or now - self._cleaned > CLEAN_EVERY:
            await self.store.clean(config.history_days, config.message_days if config.log_messages else None)
            self._cleaned = now
        self._keeps_copies = config.log_messages

    async def _end_ban(self, item: dict, now: int, config: Config):
        user = Known(item["user_id"], item["user_name"])
        try:
            await self._act("unban", user, AUTOMATIC, "The ban was temporary", config)
        except ModerationError as error:
            if error.status != 404:  # Otherwise somebody was faster.
                raise

    async def _renew(self, item: dict, now: int, config: Config):
        user_id, ends_at = item["user_id"], item["ends_at"]
        if ends_at is not None and ends_at <= now:
            await self.store.end(user_id, "mute")
            return
        member = self.guild.get_member(user_id)
        if member is None:
            return  # When they come back, returned() mutes them again.
        if now < item["applied_until"] and not member.is_timed_out():
            await self.store.end(user_id, "mute")  # Staff ended it in Discord while the bot was offline.
            return
        self._check("mute", member, member, AUTOMATIC, config)
        await self._mute(member, ends_at, now, "Automatic: this mute is longer than 28 days")

    @tracked
    async def returned(self, member):
        """Somebody joined who may still be muted."""
        async with self.lock(member.id):
            for item in await self.store.running(member.id):
                if item["kind"] != "mute" or member.is_timed_out():
                    continue
                now = int(time.time())
                if item["ends_at"] is not None and item["ends_at"] <= now:
                    await self.store.end(member.id, "mute")
                    continue
                try:
                    await self._mute(member, item["ends_at"], now, "Automatic: they were muted when they left")
                except ModerationError as error:
                    self.warn_once(f"Somebody who came back could not be muted again: {error.message}")

    @tracked
    async def timeout_changed(self, member):
        """Staff may end or replace a timeout in Discord itself. That wins over a longer mute kept here."""
        async with self.lock(member.id):
            for item in await self.store.running(member.id):
                if item["kind"] != "mute":
                    continue
                until = member.timed_out_until
                if until is None or abs(until.timestamp() - item["applied_until"]) > 120:
                    await self.store.end(member.id, "mute")

    @tracked
    async def unbanned(self, user):
        async with self.lock(user.id):
            await self.store.end(user.id, "ban")

    # ------------------------------------------------------------- people and channels

    async def find_banned(self, text: str):
        """Who is meant with an ID, a mention or a name, among the people who are banned."""
        guild = self.require_guild()
        digits = text.strip().strip("<@!>")
        try:
            if digits.isdecimal() and 0 < int(digits) < 2**63:
                return (await guild.fetch_ban(discord.Object(int(digits)))).user
            wanted = text.strip().casefold()
            async for entry in guild.bans(limit=5000):
                if wanted in (entry.user.name.casefold(), str(entry.user.global_name).casefold()):
                    return entry.user
        except discord.NotFound:
            pass
        except discord.Forbidden as error:
            raise ModerationError("The bot is missing the Ban Members permission.") from error
        except discord.HTTPException as error:
            raise ModerationError("Discord reported an error. Try again in a moment.", 502) from error
        raise ModerationError("Nobody with that ID or username is banned.", 404)

    @tracked
    async def purge(self, channel, amount: int, member, actor: Actor) -> str:
        """Delete the newest messages in a channel, or the newest ones of one member."""
        oldest = discord.utils.utcnow() - timedelta(days=14, minutes=-5)  # Discord's limit for deleting many at once.
        found, too_old = [], False
        try:
            async for message in channel.history(limit=1000 if member else amount + 50):
                if message.created_at < oldest:
                    too_old = True
                    break
                if message.pinned or (member is not None and message.author.id != member.id):
                    continue
                found.append(message)
                if len(found) == amount:
                    break
            for start in range(0, len(found), 100):
                await channel.delete_messages(found[start:start + 100], reason=f"{actor.name}: purge")
        except discord.Forbidden as error:
            raise ModerationError("The bot needs Read Message History and Manage Messages here.") from error
        except discord.HTTPException as error:
            raise ModerationError("Discord reported an error. Some messages may be left.", 502) from error
        hint = " Discord does not allow this for messages older than 14 days." if too_old else ""
        if not found:
            return f"There was nothing to delete.{hint}"
        text = f"{len(found)} {'message' if len(found) == 1 else 'messages'}"
        whose = f" from <@{member.id}>" if member else ""
        await self.note("🧹 Messages deleted", actor, f"{text}{whose} in {channel.mention}")
        return f"✅ Deleted {text}{whose}.{hint}"

    @tracked
    async def slowmode(self, channel, seconds: int, actor: Actor) -> str:
        try:
            await channel.edit(slowmode_delay=seconds, reason=f"{actor.name}: slowmode")
        except discord.Forbidden as error:
            raise ModerationError(f"The bot needs Manage Channels in {channel.mention}.") from error
        except discord.HTTPException as error:
            raise ModerationError("Discord reported an error. Try again in a moment.", 502) from error
        if not seconds:
            return f"✅ Slowmode is off in {channel.mention}."
        return f"✅ Members can write once every {describe(seconds)} in {channel.mention}."


class Known:
    """Somebody the bot only knows from its history. Discord only needs the ID."""

    bot = False

    def __init__(self, user_id: int, name: str):
        self.id = user_id
        self.name = name
