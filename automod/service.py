"""Which messages are removed, and what happens to their authors. Events and commands both end up here."""

import asyncio
import json
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import timedelta

import discord

from . import filters

STRIKE_WINDOW = 3600  # Seconds that a removed message counts towards a timeout.
REPEAT_WINDOW = 30  # Seconds within which the same message counts as repeated.
BURST_GAP = 10  # One burst of spam counts once per this many seconds.
NOTICE_GAP = 10  # Seconds between two notices to the same member.
NOTICE_STAYS = 10  # Seconds before a notice is deleted again.
MAX_RECENT = 50  # Messages remembered per member. Also the highest spam limit.
MAX_MEMBERS = 1000  # Members remembered before idle ones are dropped.
MAX_TIMEOUT_MINUTES = 28 * 24 * 60  # Discord's own limit.
MAX_IGNORED = 100
MAX_LOOKUPS = 5  # Invites looked up per message. More than that is not a conversation.
INVITE_CACHE_SECONDS = 3600
EDIT_AGE = 120  # Discord also reports an edit when a link preview loads or a message is pinned.


class AutoModError(Exception):
    """An expected failure. The message is shown to whoever asked."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Config:
    log_channel_id: int
    exempt_role_id: int
    words: str
    block_invites: bool
    allowed_invites: str
    spam_messages: int
    spam_seconds: int
    repeat_limit: int
    mention_limit: int
    notify: bool
    timeout_after: int
    timeout_minutes: int
    ignored: frozenset[int]


@dataclass(frozen=True)
class Finding:
    rule: str  # Shown to staff.
    detail: str  # Shown to staff.
    notice: str  # Shown to the member, in public, so it never repeats what was removed.


@dataclass
class Recent:
    """What a member did in the last moments. It is only kept in memory."""

    messages: deque = field(default_factory=lambda: deque(maxlen=MAX_RECENT))  # (time, content, message)
    strikes: list[float] = field(default_factory=list)
    burst_until: float = 0
    notice_until: float = 0

    def idle(self, now: float) -> bool:
        return (
            (not self.messages or now - self.messages[-1][0] > REPEAT_WINDOW * 2)
            and (not self.strikes or now - self.strikes[-1] > STRIKE_WINDOW)
        )


def _limit(value: int, low: int, high: int) -> int:
    """Bring a limit back into range. 0 and below turn it off."""
    return 0 if value <= 0 else min(max(value, low), high)


def _ignored(value: str) -> frozenset[int]:
    try:
        return frozenset(int(channel_id) for channel_id in json.loads(value))
    except (TypeError, ValueError):
        return frozenset()


def text_of(message) -> str:
    """Everything a member can write into a message, including forwarded text and polls."""
    parts = [message.content]
    parts += [snapshot.content for snapshot in message.message_snapshots]
    if message.poll is not None:
        parts += [message.poll.question, *(answer.text for answer in message.poll.answers)]
    return "\n".join(part for part in parts if part)


def _content_key(message) -> tuple | None:
    """The same for messages that say the same, also when they only repeat a picture."""
    text = " ".join(filters.clean(text_of(message)).casefold().split())
    files = tuple((attachment.filename, attachment.size) for attachment in message.attachments)
    return (text, files) if text or files else None


class AutoModService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self._recent: dict[int, Recent] = {}
        self._removed: OrderedDict[int, None] = OrderedDict()
        self._invites: OrderedDict[str, tuple[bool, float]] = OrderedDict()
        self._ignore_lock = asyncio.Lock()
        self._reported: set[str] = set()

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None before it is connected."""
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise AutoModError("The bot is still connecting to Discord. Try again in a moment.")
        return self.guild

    async def config(self) -> Config:
        values = await self.settings.all()
        return Config(
            log_channel_id=values["log_channel_id"],
            exempt_role_id=values["exempt_role_id"],
            words=values["banned_words"],
            block_invites=values["block_invites"],
            allowed_invites=values["allowed_invites"],
            spam_messages=_limit(values["spam_messages"], 3, MAX_RECENT),
            spam_seconds=min(max(values["spam_seconds"], 1), 60),
            repeat_limit=_limit(values["repeat_limit"], 2, 20),
            mention_limit=_limit(values["mention_limit"], 1, 50),
            notify=values["notify"],
            timeout_after=_limit(values["timeout_after"], 1, 20),
            timeout_minutes=min(max(values["timeout_minutes"], 1), MAX_TIMEOUT_MINUTES),
            ignored=_ignored(values["ignored_channels"]),
        )

    # --------------------------------------------------------------- checking

    @staticmethod
    def _author(message):
        """The author as a member, or None when AutoMod has nothing to say about them."""
        author = message.author
        if message.guild is None or author.bot or message.webhook_id is not None:
            return None
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return None
        # A member who just left is only known as a user, and can still be checked.
        return message.guild.get_member(author.id) or author

    @staticmethod
    def _exempt(member, channel, config: Config) -> bool:
        places = {channel.id, getattr(channel, "parent_id", None)}
        try:
            places.add(getattr(channel, "category_id", None))
        except discord.ClientException:
            pass  # A thread whose channel is not known has no known category either.
        if places & config.ignored:
            return True
        if not hasattr(member, "roles"):
            return False
        permissions = member.guild_permissions
        if permissions.administrator or permissions.manage_messages:
            return True
        return any(role.id == config.exempt_role_id for role in member.roles)

    async def check(self, message, edited: bool = False):
        """Look at one new or edited message and act on it."""
        member = self._author(message)
        if member is None or message.id in self._removed:
            return
        config = await self.config()
        if self._exempt(member, message.channel, config):
            return

        # An edit cannot mention anybody and is not another message.
        spam, burst = (None, []) if edited else self._spam(message, config)
        text = text_of(message)
        found = self._banned_word(text, config) or (None if edited else self._mentions(message, config))
        if found is None:
            found = await self._foreign_invite(text, message.guild, config)
        if found is None and spam is None:
            return

        now = time.time()
        recent = self._recent.setdefault(member.id, Recent())
        # Whoever keeps going within one burst only loses the messages.
        quiet = found is None and now < recent.burst_until
        if spam is not None and not quiet:
            recent.burst_until = now + BURST_GAP
        batch = {item.id: item for item in [*burst, message] if item.id not in self._removed}
        self._remember_removed(batch)
        # Decided before anything is awaited, so that simultaneous messages cannot both cause a timeout.
        timeout = not quiet and self._strike(member, recent, now, config)
        notice = not quiet and config.notify and now >= recent.notice_until
        if notice:
            recent.notice_until = now + NOTICE_GAP

        gone, result = await self._delete(list(batch.values()))
        results = [result]
        if timeout:
            results.append(await self._time_out(member, (found or spam).rule, config))
        if quiet:
            return
        if notice and gone:
            await self._notify(message.channel, member, found or spam)
        await self._report(message, member, found or spam, text, results, config)

    @staticmethod
    def _banned_word(text: str, config: Config) -> Finding | None:
        word = filters.find_word(text, config.words)
        return word and Finding("Banned word", word, "it contained a word that is not allowed here")

    @staticmethod
    def _mentions(message, config: Config) -> Finding | None:
        count = len(set(message.raw_mentions)) + len(set(message.raw_role_mentions))
        if not config.mention_limit or count <= config.mention_limit:
            return None
        return Finding("Too many mentions", f"{count} mentions", "it mentioned too many people")

    async def _foreign_invite(self, text: str, guild, config: Config) -> Finding | None:
        if not config.block_invites:
            return None
        allowed = filters.parse_allowed_invites(config.allowed_invites)
        codes = [code for code in filters.find_invites(text) if code not in allowed]
        for number, code in enumerate(codes):
            if number >= MAX_LOOKUPS or not await self._is_own_invite(code, guild):
                return Finding("Invite link", f"discord.gg/{code}", "invite links are not allowed here")
        return None

    async def _is_own_invite(self, code: str, guild) -> bool:
        """Whether an invite leads to this server. One that cannot be looked up does not count."""
        if guild.vanity_url_code and code.casefold() == guild.vanity_url_code.casefold():
            return True
        now = time.time()
        known = self._invites.get(code)
        if known and now < known[1]:
            return known[0]
        try:
            invite = await asyncio.wait_for(self.bot.fetch_invite(code, with_counts=False), 5)
            own = invite.guild is not None and invite.guild.id == guild.id
        except (discord.NotFound, ValueError):
            own = False
        except (discord.HTTPException, TimeoutError):
            return False  # Not remembered, because it may work next time.
        self._invites[code] = (own, now + INVITE_CACHE_SECONDS)
        while len(self._invites) > 500:
            self._invites.popitem(last=False)
        return own

    def _spam(self, message, config: Config) -> tuple[Finding | None, list]:
        """Note a message, and return the messages that together are spam.

        It uses the time Discord received them: after a lost connection, old
        messages arrive all at once.
        """
        if len(self._recent) >= MAX_MEMBERS:
            now = time.time()
            self._recent = {user_id: recent for user_id, recent in self._recent.items() if not recent.idle(now)}
        sent, key = message.created_at.timestamp(), _content_key(message)
        messages = self._recent.setdefault(message.author.id, Recent()).messages
        messages.append((sent, key, message))

        if config.spam_messages:
            burst = [item for at, _, item in messages if abs(sent - at) < config.spam_seconds]
            if len(burst) >= config.spam_messages:
                detail = f"{len(burst)} messages within {config.spam_seconds} seconds"
                return Finding("Spam", detail, "you are sending messages too quickly"), burst
        if config.repeat_limit and key is not None:
            same = [item for at, other, item in messages if other == key and abs(sent - at) < REPEAT_WINDOW]
            if len(same) >= config.repeat_limit:
                detail = f"The same message {len(same)} times within {REPEAT_WINDOW} seconds"
                return Finding("Repeated message", detail, "you are repeating the same message"), same
        return None, []

    def _remember_removed(self, message_ids):
        self._removed.update(dict.fromkeys(message_ids))
        while len(self._removed) > 1000:
            self._removed.popitem(last=False)

    @staticmethod
    def _strike(member, recent: Recent, now: float, config: Config) -> bool:
        """Count a removed message. Returns whether the member has to be timed out."""
        recent.strikes = [at for at in recent.strikes if now - at < STRIKE_WINDOW] + [now]
        if not config.timeout_after or len(recent.strikes) < config.timeout_after:
            return False
        recent.strikes = []
        # A timeout that staff gave may be longer, so it is left alone.
        return hasattr(member, "roles") and not member.is_timed_out()

    # ----------------------------------------------------------------- acting

    def _warn_once(self, problem: str):
        """Log a problem that every message would run into only once."""
        if problem not in self._reported:
            self._reported.add(problem)
            self.log.warning("%s", problem)

    async def _delete(self, messages: list) -> tuple[bool, str]:
        """Whether anything is gone, and a description for staff."""
        channels: dict[int, list] = {}
        for message in messages:
            channels.setdefault(message.channel.id, []).append(message)
        deleted = refused = failed = 0
        for batch in channels.values():
            channel = batch[0].channel
            try:
                if len(batch) == 1:
                    await batch[0].delete()
                else:
                    await channel.delete_messages(batch, reason="AutoMod")
                deleted += len(batch)
            except discord.NotFound:
                deleted += len(batch)  # Somebody was faster.
            except discord.Forbidden:
                refused += len(batch)
                self._warn_once(f"Cannot delete messages in #{channel.name}: Manage Messages is missing.")
            except discord.HTTPException as error:
                failed += len(batch)
                self.log.warning("Discord could not delete messages in #%s: %s", channel.name, error)
        lines = []
        if deleted:
            lines.append(f"Deleted {deleted} {'message' if deleted == 1 else 'messages'}")
        if refused:
            lines.append(f"⚠️ {refused} not deleted: the bot is missing the Manage Messages permission there")
        if failed:
            lines.append(f"⚠️ {failed} not deleted: Discord reported an error")
        return deleted > 0, "\n".join(lines) or "Already deleted"

    async def _time_out(self, member, rule: str, config: Config) -> str:
        minutes = config.timeout_minutes
        try:
            await member.timeout(timedelta(minutes=minutes), reason=f"AutoMod: {rule}")
        except discord.Forbidden:
            self._warn_once(
                "Cannot time a member out: the bot needs the Timeout Members permission and a role above theirs."
            )
            return "⚠️ Not timed out: the bot needs the Timeout Members permission and a role above theirs"
        except discord.HTTPException as error:
            self.log.warning("Discord could not time member %s out: %s", member.id, error)
            return "⚠️ Not timed out: Discord reported an error"
        return f"Timed out for {minutes} {'minute' if minutes == 1 else 'minutes'}"

    async def _notify(self, channel, member, finding: Finding):
        try:
            await channel.send(
                f"{member.mention} Your message was removed: {finding.notice}.", delete_after=NOTICE_STAYS,
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]),
            )
        except discord.HTTPException:
            pass  # The log channel still tells staff what happened.

    async def _report(self, message, member, finding: Finding, text: str, results: list[str], config: Config):
        if not config.log_channel_id:
            return
        channel = message.guild.get_channel(config.log_channel_id)
        if not isinstance(channel, discord.TextChannel):
            self._warn_once("The log channel no longer exists or is not a text channel.")
            return
        # Without backticks the message cannot break out of the code block.
        excerpt = text.replace("`", "'")[:1000]
        embed = discord.Embed(
            title=f"🛡️ {finding.rule}", colour=discord.Colour.orange(), timestamp=discord.utils.utcnow(),
            description=f"```\n{excerpt}\n```" if excerpt.strip() else "*No text*",
        )
        embed.add_field(name="Member", value=f"{member.mention} (`{member.id}`)")
        embed.add_field(name="Channel", value=message.channel.mention)
        embed.add_field(name="Why", value=discord.utils.escape_markdown(finding.detail)[:1000], inline=False)
        embed.add_field(name="Result", value="\n".join(results), inline=False)
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            self._warn_once("Cannot write to the log channel: View Channel, Send Messages or Embed Links is missing.")
        except discord.HTTPException as error:
            self.log.warning("Discord could not post to the log channel: %s", error)

    # --------------------------------------------------------------- commands

    async def ignore(self, channel, ignored: bool) -> str:
        guild = self._require_guild()
        async with self._ignore_lock:
            # Channels that were deleted in the meantime are dropped here.
            channel_ids = {channel_id for channel_id in (await self.config()).ignored if guild.get_channel(channel_id)}
            if ignored:
                if channel.id not in channel_ids and len(channel_ids) >= MAX_IGNORED:
                    raise AutoModError(f"AutoMod can ignore at most {MAX_IGNORED} channels. Ignore a category instead.")
                channel_ids.add(channel.id)
            else:
                channel_ids.discard(channel.id)
            await self.settings.set("ignored_channels", json.dumps(sorted(channel_ids)))
            still = not ignored and getattr(channel, "category_id", None) in channel_ids
        if still:
            return f"⚠️ {channel.mention} is still ignored, because its whole category is."
        return f"✅ AutoMod {'ignores' if ignored else 'checks'} {channel.mention} now."

    async def test(self, text: str) -> str:
        """What the word and invite filters say about a text."""
        guild = self._require_guild()
        config = await self.config()
        found = self._banned_word(text, config) or await self._foreign_invite(text, guild, config)
        if found is None:
            return "✅ This text would stay. Spam and mention limits are not part of this test."
        return f"🛡️ This would be removed. **{found.rule}:** {discord.utils.escape_markdown(found.detail)}"

    async def status(self) -> str:
        guild = self._require_guild()
        config = await self.config()
        words, _ = filters.parse_words(config.words)

        def limit(value: int, text: str) -> str:
            return text if value else "off"

        ignored = [guild.get_channel(channel_id) for channel_id in sorted(config.ignored)]
        mentions = [channel.mention for channel in ignored if channel is not None]
        shown = ", ".join(mentions[:15]) + (f" and {len(mentions) - 15} more" if len(mentions) > 15 else "")
        log_channel = guild.get_channel(config.log_channel_id) if config.log_channel_id else None
        lines = [
            f"**Banned words:** {len(words) or 'none'}",
            f"**Invite links to other servers:** {'removed' if config.block_invites else 'allowed'}",
            "**Spam:** " + limit(config.spam_messages, f"{config.spam_messages} messages in {config.spam_seconds} s"),
            "**Same message:** " + limit(config.repeat_limit, f"{config.repeat_limit} times in {REPEAT_WINDOW} s"),
            "**Mentions:** " + limit(config.mention_limit, f"at most {config.mention_limit} per message"),
            "**Timeout:** " + limit(
                config.timeout_after,
                f"{config.timeout_minutes} min after {config.timeout_after} violations within an hour",
            ),
            f"**Log channel:** {log_channel.mention if log_channel else 'none'}",
            f"**Ignored channels:** {shown or 'none'}",
        ]
        return "\n".join(lines + [f"⚠️ {problem}" for problem in self._problems(guild, config)])

    @staticmethod
    def _problems(guild, config: Config) -> list[str]:
        """What keeps AutoMod from doing its job."""
        found = []
        unusable = filters.parse_words(config.words)[1]
        if unusable:
            found.append(
                f"{len(unusable)} entries in the word list are not used. An entry needs more than `*` and at most "
                f"{filters.MAX_WORD_LENGTH} characters, and the list can have {filters.MAX_WORDS} entries."
            )
        blocked = [
            channel.mention for channel in guild.text_channels
            if not {channel.id, channel.category_id} & config.ignored
            and not channel.permissions_for(guild.me).manage_messages
        ]
        if blocked:
            more = f" and {len(blocked) - 10} more" if len(blocked) > 10 else ""
            places = ", ".join(blocked[:10]) + more
            found.append(f"The bot cannot delete messages in {places}. It needs Manage Messages.")
        if config.timeout_after and not guild.me.guild_permissions.moderate_members:
            found.append("The bot cannot time members out. It needs Timeout Members.")
        if config.exempt_role_id == guild.id:
            found.append("The role that is never checked is @everyone, so nobody is checked.")
        elif config.exempt_role_id and guild.get_role(config.exempt_role_id) is None:
            found.append("The role that is never checked no longer exists.")
        if config.log_channel_id:
            channel = guild.get_channel(config.log_channel_id)
            if not isinstance(channel, discord.TextChannel):
                found.append("The log channel no longer exists or is not a text channel.")
            else:
                mine = channel.permissions_for(guild.me)
                if not (mine.view_channel and mine.send_messages and mine.embed_links):
                    found.append("In the log channel, the bot needs View Channel, Send Messages and Embed Links.")
                if channel.permissions_for(guild.default_role).view_channel:
                    found.append("Everyone can see the log channel, and it shows the removed messages.")
        return found
