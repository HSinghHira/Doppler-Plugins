"""Everything that happens to rules, for the commands and the dashboard page alike."""

import asyncio
import functools
import hashlib
import io
import re
import time
from dataclasses import replace

import discord

from .library import examples
from .rules import (
    MAX_RULES,
    MAX_SETS,
    Rule,
    RulesError,
    RuleSet,
    build_embeds,
    check,
    rule_block,
)
from .store import Store

NO_MENTIONS = discord.AllowedMentions.none()
POST_PERMISSIONS = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("embed_links", "Embed Links"),
)
PICTURE_PERMISSION = ("attach_files", "Attach Files")
MAX_PICTURE = 2 * 1024 * 1024
MAX_STORED_PICTURES = 50


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest."""

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise RulesError("Rules Writer is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


class RulesWriterService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.store = Store(plugin.ctx.db)
        self.stopping = False
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._lock = asyncio.Lock()

    async def start(self):
        await self.store.migrate()

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while rules were still being posted.")

    # ---------------------------------------------------------------- helpers

    def require_guild(self) -> discord.Guild:
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        # Without its own member the server is unavailable, and every channel would look deleted.
        if guild is None or guild.me is None:
            raise RulesError("The bot is still connecting to Discord. Try again in a moment.", 503)
        return guild

    @staticmethod
    def missing_permissions(guild, channel, pictures: bool) -> list[str]:
        granted = channel.permissions_for(guild.me)
        wanted = (*POST_PERMISSIONS, PICTURE_PERMISSION) if pictures else POST_PERMISSIONS
        return [name for attribute, name in wanted if not getattr(granted, attribute)]

    def _check_channel(self, guild, channel, rules: RuleSet):
        if not isinstance(channel, discord.TextChannel):
            raise RulesError("Rules can only be posted in a text channel.")
        missing = self.missing_permissions(guild, channel, bool(rules.uploads))
        if missing:
            raise RulesError(f"In #{channel.name} I am missing: {', '.join(missing)}.")
        if not rules.rules:
            raise RulesError("Add at least one rule before you post them.")

    async def files(self, rules: RuleSet) -> list[discord.File]:
        files = []
        for shown_as, name in rules.uploads.items():
            data = await self.store.picture(name)
            if data is None:
                raise RulesError("An uploaded picture is gone. Upload it again.")
            files.append(discord.File(io.BytesIO(data), filename=shown_as))
        return files

    @staticmethod
    def _find(sets: list[RuleSet], title: str) -> RuleSet:
        for rules in sets:
            if rules.title.casefold() == title.strip().casefold():
                return rules
        raise RulesError("There are no rules with that title. `/rules list` shows them all.")

    def _refused(self, rules: RuleSet, error: discord.HTTPException) -> RulesError:
        self.log.warning("Discord refused the rules %r: %s", rules.title, error)
        if isinstance(error, discord.Forbidden):
            return RulesError("Discord did not let me do that. Check my permissions in the channel.")
        if error.status == 400:
            return RulesError("Discord did not accept the rules. Check the addresses of the pictures.")
        return RulesError("Discord did not answer properly. Try again in a moment.", 502)

    # ----------------------------------------------------------------- saving

    async def _save(self, guild, wanted: RuleSet, channel=None) -> tuple[RuleSet, str]:
        """Check, show in Discord, and then save. Returns the stored rules and a warning.

        When Discord refuses them, nothing is saved. Without a channel, rules
        that are posted stay where they are.
        """
        sets = await self.store.all()
        before = next((rules for rules in sets if rules.id == wanted.id), None)
        if wanted.id and before is None:
            raise RulesError("These rules were deleted in the meantime.", 404)
        if before is None and len(sets) >= MAX_SETS:
            raise RulesError(f"There can be at most {MAX_SETS} sets of rules. Delete one first.")
        if any(rules.title.casefold() == wanted.title.casefold() and rules.id != wanted.id for rules in sets):
            raise RulesError("There are already rules with that title.")
        place = before or RuleSet(title="")
        rules = replace(
            wanted, channel_id=place.channel_id, message_id=place.message_id, updated_at=place.updated_at
        )
        if rules != before:
            rules = replace(rules, updated_at=int(time.time()))
        check(rules)

        current = guild.get_channel(rules.channel_id) if rules.message_id else None
        target = channel or current
        if target is not None:
            self._check_channel(guild, target, rules)
        warning = ""
        if current is not None and target.id == current.id:
            if await self._update(current, rules):
                return await self._stored(rules), ""
            current = None
        if channel is None:
            if rules.message_id:
                rules = replace(rules, channel_id=0, message_id=0)
                warning = "Saved, but the message in Discord was deleted. Post the rules again."
            return await self._stored(rules), warning

        try:
            message = await channel.send(
                embeds=build_embeds(rules), files=await self.files(rules), allowed_mentions=NO_MENTIONS
            )
        except discord.HTTPException as error:
            raise self._refused(rules, error) from error
        old, rules = rules, await self._stored(replace(rules, channel_id=channel.id, message_id=message.id))
        if current is not None and not await self._remove_message(guild, old):
            warning = "The rules are posted, but the previous message could not be deleted. Delete it by hand."
        return rules, warning

    async def _stored(self, rules: RuleSet) -> RuleSet:
        rules = await self.store.save(rules)
        await self.store.forget_unused_pictures()
        return rules

    async def _update(self, channel, rules: RuleSet) -> bool:
        """Change the posted message. False when it no longer exists."""
        try:
            await channel.get_partial_message(rules.message_id).edit(
                embeds=build_embeds(rules), attachments=await self.files(rules), allowed_mentions=NO_MENTIONS
            )
        except discord.NotFound:
            return False
        except discord.HTTPException as error:
            raise self._refused(rules, error) from error
        return True

    async def _remove_message(self, guild, rules: RuleSet) -> bool:
        channel = guild.get_channel(rules.channel_id) if rules.message_id else None
        if channel is None:
            return True
        try:
            await channel.get_partial_message(rules.message_id).delete()
        except discord.NotFound:
            pass
        except discord.HTTPException as error:
            self.log.warning("Could not delete the message of the rules %r: %s", rules.title, error)
            return False
        return True

    @operation
    async def messages_deleted(self, message_ids):
        """Somebody deleted messages in Discord, perhaps one with rules."""
        await self.store.forget_messages(message_ids)

    # -------------------------------------------------------------- dashboard

    @operation
    async def all(self) -> list[RuleSet]:
        return await self.store.all()

    @operation
    async def save(self, rules: RuleSet, channel_id: int) -> tuple[RuleSet, str]:
        guild = self.require_guild()
        channel = guild.get_channel(channel_id) if channel_id else None
        if channel_id and channel is None:
            raise RulesError("That channel no longer exists.")
        async with self._lock:
            return await self._save(guild, rules, channel)

    @operation
    async def delete(self, set_id: int) -> str:
        """Delete rules and their message. Returns a warning."""
        guild = self.require_guild()
        async with self._lock:
            rules = next((rules for rules in await self.store.all() if rules.id == set_id), None)
            if rules is None:
                raise RulesError("These rules are already deleted.", 404)
            await self.store.delete(set_id)
            if await self._remove_message(guild, rules):
                return ""
        return "The rules are deleted, but their message could not be. Delete it by hand."

    @operation
    async def add_picture(self, data: bytes) -> str:
        """Keep an uploaded picture and return how rules refer to it."""
        kinds = {b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpg", b"GIF87a": "gif", b"GIF89a": "gif"}
        kind = next((kind for start, kind in kinds.items() if data.startswith(start)), None)
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            kind = "webp"
        if kind is None:
            raise RulesError("Only PNG, JPEG, GIF and WebP pictures can be used.")
        if len(data) > MAX_PICTURE:
            raise RulesError(f"The picture is too large. It can have at most {MAX_PICTURE // 1024 // 1024} MB.", 413)
        async with self._lock:
            await self.store.forget_unused_pictures()
            if await self.store.count_pictures() >= MAX_STORED_PICTURES:
                raise RulesError("Too many pictures were uploaded. Unused ones are deleted after a day.")
            name = f"{hashlib.sha256(data).hexdigest()[:32]}.{kind}"
            await self.store.add_picture(name, data)
        return f"upload:{name}"

    @operation
    async def picture(self, name: str) -> bytes:
        data = await self.store.picture(name)
        if data is None:
            raise RulesError("That picture is gone. Upload it again.", 404)
        return data

    # --------------------------------------------------------------- commands

    @operation
    async def titles(self, text: str) -> list[str]:
        return [rules.title for rules in await self.store.all() if text.casefold() in rules.title.casefold()]

    @operation
    async def create(self, title: str, example: str) -> tuple[str, RuleSet]:
        guild = self.require_guild()
        _, rules = examples()[example]
        async with self._lock:
            rules, _ = await self._save(guild, replace(rules, title=title))
        return f"✅ Created **{rules.title}**. Change it with `/rules add` and `/rules edit`, then post it.", rules

    @operation
    async def change(self, title: str, done: str, changes) -> tuple[str, RuleSet]:
        """Apply `changes` to the rules with this title, and update their message."""
        guild = self.require_guild()
        async with self._lock:
            rules, warning = await self._save(guild, changes(self._find(await self.store.all(), title)))
        return f"✅ {done}" + (f"\n⚠️ {warning}" if warning else ""), rules

    @staticmethod
    def insert(rules: RuleSet, rule: Rule, position: int | None) -> RuleSet:
        if len(rules.rules) >= MAX_RULES:
            raise RulesError(f"There can be at most {MAX_RULES} rules in one set.")
        index = len(rules.rules) if position is None else position - 1
        return replace(rules, rules=(*rules.rules[:index], rule, *rules.rules[index:]))

    @staticmethod
    def rule(rules: RuleSet, number: int) -> Rule:
        if not 1 <= number <= len(rules.rules):
            raise RulesError(f"**{rules.title}** has no rule {number}.")
        return rules.rules[number - 1]

    @operation
    async def post(self, title: str, channel) -> str:
        guild = self.require_guild()
        async with self._lock:
            rules, warning = await self._save(guild, self._find(await self.store.all(), title), channel)
        return f"✅ **{rules.title}** is posted here." + (f"\n⚠️ {warning}" if warning else "")

    @operation
    async def find(self, title: str) -> RuleSet:
        return self._find(await self.store.all(), title)

    @operation
    async def overview(self) -> str:
        sets = await self.store.all()
        if not sets:
            return "There are no rules yet. Create some with `/rules create`."
        return "\n".join(
            f"**{rules.title}** ({len(rules.rules)} {'rule' if len(rules.rules) == 1 else 'rules'}): "
            + (self._link(rules) or "not posted") for rules in sets
        )

    def _link(self, rules: RuleSet) -> str:
        """Where the rules are posted, or nothing."""
        if not rules.message_id:
            return ""
        return f"https://discord.com/channels/{self.require_guild().id}/{rules.channel_id}/{rules.message_id}"

    # ---------------------------------------------------------------- quoting

    async def _quotable(self) -> list[RuleSet]:
        """Posted rules first, because those are the ones that members know."""
        sets = [rules for rules in await self.store.all() if rules.rules]
        return sorted(sets, key=lambda rules: not rules.message_id)

    @operation
    async def suggestions(self, text: str) -> list[tuple[str, str]]:
        """A name and a value for every rule that fits what was typed so far."""
        sets, found = await self._quotable(), []
        for rules in sets:
            for number, rule in enumerate(rules.rules, start=1):
                name = f"{number}. {rule.title or ' '.join(rule.text.split())}"
                if len(sets) > 1:
                    name = f"{name[:60]} ({rules.title[:35]})"
                if text.strip().casefold() in name.casefold():
                    found.append((name[:100], f"{rules.id}:{number}"))
        return found[:25]

    @operation
    async def quote(self, chosen: str) -> discord.Embed:
        """One rule. `chosen` is a suggestion's value, or just a number that somebody typed."""
        match = re.fullmatch(r"(?:([0-9]{1,18}):)?([0-9]{1,4})\.?", chosen.strip())
        sets = await self._quotable()
        rules = next((rules for rules in sets if not match or not match[1] or rules.id == int(match[1])), None)
        if match is None or rules is None:
            raise RulesError("Choose a rule from the list, or enter its number.")
        number = int(match[2])
        self.rule(rules, number)
        text = rule_block(rules, number)
        if link := self._link(rules):
            text += f"\n\n[Read all rules]({link})"
        return discord.Embed(description=text, colour=rules.colour).set_author(name=rules.title)
