"""Edited and deleted messages. Discord does not say what a deleted message was, so copies are kept for a while."""

import io

import discord

from .checker import Checker, places_of, text_of
from .errors import tracked
from .moderation import Moderation, plain

BLUE, RED = discord.Colour(0x5865F2), discord.Colour(0xED4245)
MAX_CONTENT = 6000
MAX_FILES = 10


def _quote(text: str, most: int) -> str:
    """Text in a code block, which it cannot break out of."""
    text = text.replace("`", "'")
    if not text.strip():
        return "*No text*"
    return f"```\n{text[:most]}{'…' if len(text) > most else ''}\n```"


def _files(message) -> str:
    return ", ".join(attachment.filename[:100] for attachment in message.attachments[:MAX_FILES])


class MessageLog:
    def __init__(self, moderation: Moderation, checker: Checker):
        self.moderation = moderation
        self.work = moderation.work
        self.store = moderation.store
        self.checker = checker

    @tracked
    async def remember(self, message):
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        config = await self.moderation.config()
        if not config.log_messages or not config.message_log_channel_id:
            return
        if places_of(message.channel) & (config.unlogged | {config.log_channel_id, config.message_log_channel_id}):
            return
        text, files = text_of(message)[:MAX_CONTENT], _files(message)
        if text or files:
            await self.store.keep(
                message.id, message.channel.id, message.author.id, str(message.author.name)[:100], text, files,
                int(message.created_at.timestamp()),
            )

    @tracked
    async def edited(self, message):
        config = await self.moderation.config()
        before = await self.store.copy(message.id) if config.log_messages else None
        text = text_of(message)[:MAX_CONTENT]
        if before is None or before["content"] == text or self.checker.was_removed(message.id):
            return
        await self.store.keep(*{**before, "content": text}.values())
        embed = self._embed("✏️ Message edited", BLUE, before)
        embed.add_field(name="Before", value=_quote(before["content"], 1000), inline=False)
        embed.add_field(name="After", value=_quote(text, 1000), inline=False)
        embed.add_field(name="Message", value=message.jump_url, inline=False)
        await self.moderation.post(config.message_log_channel_id, embed)

    @staticmethod
    def _embed(title: str, colour, copy: dict) -> discord.Embed:
        embed = discord.Embed(title=title, colour=colour, timestamp=discord.utils.utcnow())
        embed.add_field(name="Member", value=f"<@{copy['author_id']}> {plain(copy['author_name'])}")
        embed.add_field(name="Channel", value=f"<#{copy['channel_id']}>")
        embed.add_field(name="Written", value=f"<t:{copy['created_at']}:f>")
        return embed

    @tracked
    async def deleted(self, message_ids):
        """Messages without a copy are left out: nothing is known about them, not even who wrote them."""
        config = await self.moderation.config()
        copies = await self.store.take_copies(list(message_ids))
        copies = [copy for copy in copies if not self.checker.was_removed(copy["id"])]
        if not copies or not config.log_messages:
            return
        if len(copies) == 1:
            embed = self._embed("🗑️ Message deleted", RED, copies[0])
            embed.description = _quote(copies[0]["content"], 3500)
            if copies[0]["files"]:
                embed.add_field(name="Files", value=plain(copies[0]["files"]), inline=False)
            await self.moderation.post(config.message_log_channel_id, embed)
            return
        embed = discord.Embed(
            title="🗑️ Messages deleted", colour=RED, timestamp=discord.utils.utcnow(),
            description=f"{len(copies)} messages in <#{copies[0]['channel_id']}>. The file has all of them.",
        )
        lines = []
        for copy in copies:
            at = discord.utils.snowflake_time(copy["id"]).strftime("%Y-%m-%d %H:%M:%S UTC")
            files = f" [files: {copy['files']}]" if copy["files"] else ""
            lines.append(f"{at} {copy['author_name']} ({copy['author_id']}): {copy['content']}{files}")
        file = discord.File(io.BytesIO("\n".join(lines).encode("utf-8", "replace")), "deleted-messages.txt")
        await self.moderation.post(config.message_log_channel_id, embed, file)
