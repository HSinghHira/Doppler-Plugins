"""Which messages break a rule, and what happens to them. The history and punishments are in moderation.py."""

import asyncio
import json
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

import discord

from . import clash, filters
from .config import MAX_CHANNELS, MAX_RECENT, MAX_ROLES, RULES, Config
from .durations import describe
from .errors import ModerationError, tracked
from .moderation import Moderation, plain

REPEAT_WINDOW = 30  # Seconds within which the same message counts as repeated.
BURST_GAP = 10  # One burst of spam counts once per this many seconds.
NOTICE_GAP = 10  # Seconds between two notices to the same member.
NOTICE_STAYS = 10  # Seconds before a notice is deleted again.
MAX_MEMBERS = 1000  # Members remembered before idle ones are dropped.
MAX_LOOKUPS = 5  # Invites looked up per message. More than that is not a conversation.
INVITE_CACHE_SECONDS = 3600
EDIT_AGE = 120  # Discord also reports an edit when a link preview loads or a message is pinned.
RULE_NAMES = {rule.id: rule.name for rule in RULES}


@dataclass(frozen=True)
class Finding:
    rule: str  # The rule's ID.
    detail: str  # Shown to staff.
    notice: str  # Shown to the member, in public, so it never repeats what was removed.

    @property
    def name(self) -> str:
        return RULE_NAMES[self.rule]


@dataclass
class Recent:
    """What a member did in the last moments. It is only kept in memory."""

    # (time, content, message, counts as spam, counts as repeated)
    messages: deque = field(default_factory=lambda: deque(maxlen=MAX_RECENT))
    burst_until: float = 0
    notice_until: float = 0

    def idle(self, now: float) -> bool:
        return not self.messages or now - self.messages[-1][0] > REPEAT_WINDOW * 2


def places_of(channel) -> set[int]:
    """The IDs that stand for a channel in a list: its own, its category's, and for a thread its channel's."""
    places = {channel.id, getattr(channel, "parent_id", None)}
    try:
        places.add(getattr(channel, "category_id", None))
    except discord.ClientException:
        pass  # A thread whose channel is not known has no known category either.
    return places - {None}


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


class Checker:
    def __init__(self, moderation: Moderation):
        self.moderation = moderation
        self.work = moderation.work
        self.bot = moderation.bot
        self.log = moderation.log
        self.settings = moderation.settings
        self._recent: dict[int, Recent] = {}
        self._removed: OrderedDict[int, None] = OrderedDict()
        self._warned: OrderedDict[int, None] = OrderedDict()
        self._invites: OrderedDict[str, tuple[bool, float]] = OrderedDict()
        self._list_lock = asyncio.Lock()

    # --------------------------------------------------------------- checking

    @staticmethod
    def _author(message):
        """The author as a member, or None when the filters have nothing to say about them."""
        author = message.author
        if message.guild is None or author.bot or message.webhook_id is not None:
            return None
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return None
        # A member who just left is only known as a user, and can still be checked.
        return message.guild.get_member(author.id) or author

    @staticmethod
    def _exempt(member, places: set[int], config: Config) -> bool:
        if places & config.ignored:
            return True
        if not hasattr(member, "roles"):
            return False
        permissions = member.guild_permissions
        if permissions.administrator or permissions.manage_messages or Moderation.is_immune(member, config):
            return True
        return any(role.id == config.exempt_role_id for role in member.roles)

    @tracked
    async def check(self, message, edited: bool = False):
        """Look at one new or edited message and act on it."""
        member = self._author(message)
        if member is None or message.id in self._removed:
            return
        config = await self.moderation.config()
        places = places_of(message.channel)
        if self._exempt(member, places, config):
            return
        roles = {role.id for role in getattr(member, "roles", ())}

        def applies(rule: str) -> bool:
            options = config.rule(rule)
            return not (places & options.channels or roles & options.roles)

        # An edit cannot mention anybody and is not another message.
        spam, burst = (None, []) if edited else self._spam(message, config, applies)
        text = text_of(message)
        found = [] if edited else self._mentions(message, config)
        found = [finding for finding in self._look(text, config) + found if applies(finding.rule)]
        # Looking up an invite takes a moment, so it is left out when it would change nothing.
        if applies("invites") and not any(config.rule(finding.rule).action == "both" for finding in found):
            found += await self._foreign_invite(text, message.guild, config)
        if not found and spam is None:
            return

        now = time.time()
        recent = self._recent.setdefault(member.id, Recent())
        # Whoever keeps going within one burst only loses the messages.
        quiet = not found and now < recent.burst_until
        if spam is not None:
            if not quiet:
                recent.burst_until = now + BURST_GAP
            found.append(spam)
        actions = {config.rule(finding.rule).action for finding in found}
        if edited and actions == {"warn"} and message.id in self._warned:
            return  # One message that stays is one warning, however often it is edited.
        delete, warn = actions != {"warn"}, actions != {"delete"} and not quiet
        batch = []
        if delete:
            with_burst = burst if spam and config.rule(spam.rule).action != "warn" else []
            batch = {item.id: item for item in [*with_burst, message] if item.id not in self._removed}
            self._remember(self._removed, batch)
            batch = list(batch.values())
        # Decided before anything is awaited, because messages arrive at the same time.
        notice = not quiet and config.notify and now >= recent.notice_until
        if notice:
            recent.notice_until = now + NOTICE_GAP

        gone, results = False, []
        if delete:
            gone, result = await self._delete(batch)
            results.append(result)
        first = found[0]
        if warn:
            self._remember(self._warned, [message.id])
            reason = f"{first.name}: {first.detail}"[:300]
            results += await self.moderation.automatic_warning(member, reason, config)
        if quiet:
            return
        if notice and (gone or not delete):
            await self._notify(message.channel, member, first, gone)
        await self._report(message, member, found, text, results, config)

    @staticmethod
    def _look(text: str, config: Config) -> list[Finding]:
        """What the text alone says."""
        found = []
        if word := filters.find_word(text, config.words):
            found.append(Finding("words", word, "it contained a word that is not allowed here"))
        if config.block_links and (site := filters.find_link(text, config.allowed_links)):
            found.append(Finding("links", site[:200], "links are not allowed here"))
        if config.block_zalgo and filters.is_zalgo(text):
            found.append(Finding("zalgo", "Stacked accents", "it contained distorted text"))
        if config.caps_percent and (share := filters.capitals(text)) >= config.caps_percent:
            found.append(Finding("caps", f"{share}% capital letters", "it had too many capital letters"))
        if config.emoji_limit and (count := filters.count_emojis(text)) > config.emoji_limit:
            found.append(Finding("emojis", f"{count} emojis", "it had too many emojis"))
        if config.spoiler_limit and (count := filters.count_spoilers(text)) > config.spoiler_limit:
            found.append(Finding("spoilers", f"{count} spoilers", "it had too many spoilers"))
        return found

    @staticmethod
    def _mentions(message, config: Config) -> list[Finding]:
        count = len(set(message.raw_mentions)) + len(set(message.raw_role_mentions))
        if not config.mention_limit or count <= config.mention_limit:
            return []
        return [Finding("mentions", f"{count} mentions", "it mentioned too many people")]

    async def _foreign_invite(self, text: str, guild, config: Config) -> list[Finding]:
        if not config.block_invites:
            return []
        allowed = filters.parse_allowed_invites(config.allowed_invites)
        codes = [code for code in filters.find_invites(text) if code not in allowed]
        for number, code in enumerate(codes):
            if number >= MAX_LOOKUPS or not await self._is_own_invite(code, guild):
                return [Finding("invites", f"discord.gg/{code}", "invite links are not allowed here")]
        return []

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

    def _spam(self, message, config: Config, applies) -> tuple[Finding | None, list]:
        """Note a message, and return the messages that together are spam.

        It uses the time Discord received them: after a lost connection, old
        messages arrive all at once.
        """
        if len(self._recent) >= MAX_MEMBERS:
            now = time.time()
            self._recent = {user_id: recent for user_id, recent in self._recent.items() if not recent.idle(now)}
        sent, key = message.created_at.timestamp(), _content_key(message)
        messages = self._recent.setdefault(message.author.id, Recent()).messages
        # A filter must not count, or delete, messages from places where it is off.
        spam, repeat = bool(config.spam_messages) and applies("spam"), bool(config.repeat_limit) and applies("repeat")
        messages.append((sent, key, message, spam, repeat))

        if spam:
            burst = [item for at, _, item, counts, _ in messages if counts and abs(sent - at) < config.spam_seconds]
            if len(burst) >= config.spam_messages:
                detail = f"{len(burst)} messages within {config.spam_seconds} seconds"
                return Finding("spam", detail, "you are sending messages too quickly"), burst
        if repeat and key is not None:
            same = [
                item for at, other, item, _, counts in messages
                if counts and other == key and abs(sent - at) < REPEAT_WINDOW
            ]
            if len(same) >= config.repeat_limit:
                detail = f"The same message {len(same)} times within {REPEAT_WINDOW} seconds"
                return Finding("repeat", detail, "you are repeating the same message"), same
        return None, []

    @staticmethod
    def _remember(known: OrderedDict, message_ids):
        known.update(dict.fromkeys(message_ids))
        while len(known) > 1000:
            known.popitem(last=False)

    def was_removed(self, message_id: int) -> bool:
        """Whether a filter took this message away. It is reported already."""
        return message_id in self._removed

    # ----------------------------------------------------------------- acting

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
                self.moderation.warn_once(f"Cannot delete messages in #{channel.name}: Manage Messages is missing.")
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

    async def _notify(self, channel, member, finding: Finding, gone: bool):
        text = "Your message was removed" if gone else "Please follow the rules"
        try:
            await channel.send(
                f"{member.mention} {text}: {finding.notice}.", delete_after=NOTICE_STAYS,
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]),
            )
        except discord.HTTPException:
            pass  # The log channel still tells staff what happened.

    async def _report(self, message, member, found: list[Finding], text: str, results: list[str], config: Config):
        # Without backticks the message cannot break out of the code block.
        excerpt = text.replace("`", "'")[:1000]
        embed = discord.Embed(
            title=f"🛡️ {found[0].name}", colour=discord.Colour.orange(), timestamp=discord.utils.utcnow(),
            description=f"```\n{excerpt}\n```" if excerpt.strip() else "*No text*",
        )
        embed.add_field(name="Member", value=f"{member.mention} (`{member.id}`)")
        embed.add_field(name="Channel", value=message.channel.mention)
        why = [plain(found[0].detail, 300), *(f"{item.name}: {plain(item.detail, 100)}" for item in found[1:])]
        embed.add_field(name="Why", value="\n".join(why)[:1000], inline=False)
        embed.add_field(name="Result", value="\n".join(results)[:1000], inline=False)
        await self.moderation.post(config.log_channel_id, embed)

    # --------------------------------------------------------------- commands

    async def _change_list(self, key: str, item_id: int, add: bool, exists, most: int, too_many: str) -> set[int]:
        async with self._list_lock:
            config = await self.moderation.config()
            saved = config.ignored if key == "ignored_channels" else config.immune
            # What was deleted in the meantime is dropped here.
            kept = {known for known in saved if exists(known)}
            if add and item_id not in kept and len(kept) >= most:
                raise ModerationError(too_many)
            kept = kept | {item_id} if add else kept - {item_id}
            await self.settings.set(key, json.dumps(sorted(kept)))
            return kept

    @tracked
    async def ignore(self, channel, ignored: bool) -> str:
        guild = self.moderation.require_guild()
        channel_ids = await self._change_list(
            "ignored_channels", channel.id, ignored, guild.get_channel, MAX_CHANNELS,
            f"There can be at most {MAX_CHANNELS} ignored channels. Ignore a category instead.",
        )
        if not ignored and getattr(channel, "category_id", None) in channel_ids:
            return f"⚠️ {channel.mention} is still ignored, because its whole category is."
        return f"✅ The filters {'ignore' if ignored else 'check'} {channel.mention} now."

    @tracked
    async def immune(self, role, immune: bool) -> str:
        guild = self.moderation.require_guild()
        if role.id == guild.id:
            raise ModerationError("With @everyone, nobody could be punished any more.")
        await self._change_list(
            "immune_roles", role.id, immune, guild.get_role, MAX_ROLES,
            f"There can be at most {MAX_ROLES} immune roles.",
        )
        return f"✅ Members with {role.mention} {'are immune' if immune else 'can be punished'} now."

    @tracked
    async def find(self, text: str) -> list[dict]:
        """What the filters say about a text."""
        guild, config = self.moderation.require_guild(), await self.moderation.config()
        found = self._look(text, config) + await self._foreign_invite(text, guild, config)
        return [
            {"rule": item.rule, "name": item.name, "detail": item.detail, "action": config.rule(item.rule).action}
            for item in found
        ]

    async def test(self, text: str) -> str:
        found = await self.find(text)
        if not found:
            return "✅ No filter objects to this text. Spam and mention limits are not part of this test."
        does = {
            "both": "deleted, with a warning", "delete": "deleted, without a warning", "warn": "kept, with a warning",
        }
        lines = [f"- **{item['name']}** ({does[item['action']]}): {plain(item['detail'], 200)}" for item in found]
        return "\n".join(["🛡️ This text breaks these rules:", *lines])

    async def status(self) -> str:
        guild, config = self.moderation.require_guild(), await self.moderation.config()
        words, _ = filters.parse_words(config.words)

        def limit(value, text: str) -> str:
            return text if value else "off"

        ignored = [guild.get_channel(channel_id) for channel_id in sorted(config.ignored)]
        mentions = [channel.mention for channel in ignored if channel is not None]
        shown = ", ".join(mentions[:10]) + (f" and {len(mentions) - 10} more" if len(mentions) > 10 else "")
        log_channel = guild.get_channel(config.log_channel_id) if config.log_channel_id else None
        names = {"mute": "Timeout", "kick": "Kick", "ban": "Ban"}
        lines = [
            f"**Banned words:** {len(words) or 'none'}",
            f"**Invite links to other servers:** {'not allowed' if config.block_invites else 'allowed'}",
            f"**Links:** {'not allowed' if config.block_links else 'allowed'}",
            "**Spam:** " + limit(config.spam_messages, f"{config.spam_messages} messages in {config.spam_seconds} s"),
            "**Same message:** " + limit(config.repeat_limit, f"{config.repeat_limit} times in {REPEAT_WINDOW} s"),
            "**Mentions:** " + limit(config.mention_limit, f"at most {config.mention_limit} per message"),
            "**Capital letters:** " + limit(config.caps_percent, f"less than {config.caps_percent}%"),
            "**Emojis:** " + limit(config.emoji_limit, f"at most {config.emoji_limit} per message"),
            "**Spoilers:** " + limit(config.spoiler_limit, f"at most {config.spoiler_limit} per message"),
            "**Distorted text:** " + limit(config.block_zalgo, "not allowed"),
            *(
                f"**{names[step.action]}:** " + limit(
                    step.count,
                    f"{describe(step.seconds) + ' ' if step.seconds else ''}after {step.count} "
                    f"{'warning' if step.count == 1 else 'warnings'} within {describe(step.window)}",
                )
                for step in reversed(config.steps)
            ),
            f"**Edited and deleted messages:** {'logged' if config.log_messages else 'not logged'}",
            f"**Log channel:** {log_channel.mention if log_channel else 'none'}",
            f"**Ignored channels:** {shown or 'none'}",
        ]
        problems = self.problems(guild, config)
        if clashing := await clash.notice(self.bot, self.moderation.missing):
            problems.insert(0, clashing)
        return "\n".join(lines + [f"⚠️ {problem}" for problem in problems])

    @classmethod
    def problems(cls, guild, config: Config) -> list[str]:
        """What keeps the plugin from doing its job."""
        found = []
        unusable = filters.parse_words(config.words)[1]
        if unusable:
            found.append(
                f"{len(unusable)} entries in the word list are not used. An entry needs more than * and at most "
                f"{filters.MAX_WORD_LENGTH} characters, and the list can have {filters.MAX_WORDS} entries."
            )
        blocked = [
            f"#{channel.name}" for channel in guild.text_channels
            if not {channel.id, channel.category_id} & config.ignored
            and not channel.permissions_for(guild.me).manage_messages
        ]
        if blocked:
            more = f" and {len(blocked) - 10} more" if len(blocked) > 10 else ""
            places = ", ".join(blocked[:10]) + more
            found.append(f"The bot cannot delete messages in {places}. It needs Manage Messages.")
        mine = guild.me.guild_permissions
        missing = [
            name for attribute, name in (
                ("moderate_members", "Timeout Members"), ("kick_members", "Kick Members"),
                ("ban_members", "Ban Members"),
            ) if not getattr(mine, attribute)
        ]
        if missing:
            found.append(f"The bot cannot mute, kick or ban everybody it should. It needs {', '.join(missing)}.")
        if config.exempt_role_id == guild.id:
            found.append("The role that is never checked is @everyone, so nobody is checked.")
        elif config.exempt_role_id and guild.get_role(config.exempt_role_id) is None:
            found.append("The role that is never checked no longer exists.")
        found += cls._channel_problems(guild, config.log_channel_id, "log channel", "it shows the removed messages")
        if config.log_messages:
            if not config.message_log_channel_id:
                found.append("Edited and deleted messages are not logged, because no log channel is chosen.")
            else:
                if config.message_log_channel_id != config.log_channel_id:
                    found += cls._channel_problems(
                        guild, config.message_log_channel_id, "channel for edited and deleted messages",
                        "it shows what members wrote",
                    )
                channel = guild.get_channel(config.message_log_channel_id)
                if isinstance(channel, discord.TextChannel) and not channel.permissions_for(guild.me).attach_files:
                    found.append("The bot needs Attach Files to log many deleted messages at once.")
        return found

    @staticmethod
    def _channel_problems(guild, channel_id: int, name: str, why: str) -> list[str]:
        if not channel_id:
            return []
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return [f"The {name} no longer exists or is not a text channel."]
        found = []
        mine = channel.permissions_for(guild.me)
        if not (mine.view_channel and mine.send_messages and mine.embed_links):
            found.append(f"In the {name}, the bot needs View Channel, Send Messages and Embed Links.")
        if channel.permissions_for(guild.default_role).view_channel:
            found.append(f"Everyone can see the {name}, and {why}.")
        return found
