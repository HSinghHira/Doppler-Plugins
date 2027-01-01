"""Slash commands, and the events that tell about stars."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import StarboardError
from .messages import NO_MENTIONS, plain
from .service import StarboardService


async def reply(interaction: discord.Interaction, content: str | None = None, **options):
    """Answer whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    options.setdefault("ephemeral", True)
    try:
        await send(content, allowed_mentions=NO_MENTIONS, **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def quote(text: str, limit: int = 90) -> str:
    return plain(text if len(text) <= limit else text[:limit - 1] + "…")


class StarboardCog(commands.Cog):
    starboard = app_commands.Group(name="starboard", description="The server's best messages", guild_only=True)
    staff = app_commands.Group(
        name="starboard-admin", description="Manage the starboard", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: StarboardService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, StarboardError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A Starboard command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    # ---------------------------------------------------------------- members

    async def _begin(self, interaction: discord.Interaction):
        """Answer in private where somebody reads along who cannot see the highlights channel."""
        private = not await self.service.is_open(interaction.channel)
        await interaction.response.defer(ephemeral=private, thinking=True)

    @starboard.command(name="top", description="Show the messages and members with the most stars")
    async def top(self, interaction: discord.Interaction):
        await self._begin(interaction)
        posts, authors = await self.service.best(interaction.user)
        embed = discord.Embed(title="⭐ Starboard", colour=0xFFB81C)
        if posts:
            embed.add_field(name="Top messages", inline=False, value="\n".join(
                f"**{post['stars']:,}** · [{quote(post['excerpt'], 50)}]({post['repost']})" for post in posts
            )[:1024])
            lines = [f"**{entry['rank']}.** {quote(entry['name'], 40)}: {entry['stars']:,} stars" for entry in authors]
            embed.add_field(name="Top members", inline=False, value="\n".join(lines[:10])[:1024])
        else:
            embed.description = "No message has enough stars yet."
        await reply(interaction, embed=embed)

    @starboard.command(name="random", description="Show one of the server's best messages")
    async def random(self, interaction: discord.Interaction):
        await self._begin(interaction)
        post = await self.service.surprise(interaction.user)
        if post is None:
            await reply(interaction, "No message has enough stars yet.")
            return
        embed = discord.Embed(
            description=f"{quote(post['excerpt'], 200)}\n\n[See it in the starboard]({post['repost']})",
            colour=0xFFB81C,
        )
        embed.set_author(name=post["name"])
        embed.set_footer(text=f"⭐ {post['stars']:,}")
        await reply(interaction, embed=embed)

    # ------------------------------------------------------------------ staff

    @staff.command(name="add", description="Put a message on the starboard, whatever its stars")
    @app_commands.describe(link="The message's link, from Copy Message Link")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def add(self, interaction: discord.Interaction, link: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        new = await self.service.add(link, interaction.user)
        await reply(interaction, "✅ The message is on the starboard." if new else
                    "✅ It was there already. It now stays without stars, too.")

    @staff.command(name="remove", description="Take a message off the starboard for good")
    @app_commands.describe(link="The link of the original message or of the repost")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def remove(self, interaction: discord.Interaction, link: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.remove_link(link)
        await reply(interaction, "✅ The message is off the starboard, and stars do not bring it back.")

    @staff.command(name="ignore", description="Choose whether messages from a channel can get on the starboard")
    @app_commands.describe(channel="A channel, or a category with everything in it",
                           ignored="Set this to False to include the channel again")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def ignore(self, interaction: discord.Interaction, channel: discord.abc.GuildChannel, ignored: bool = True):
        await interaction.response.defer(ephemeral=True, thinking=True)
        now = await self.service.ignore(channel, ignored)
        if now and not ignored:
            await reply(interaction, f"⚠️ {channel.mention} is still ignored, because its whole category is.")
        else:
            await reply(interaction, f"✅ Messages from {channel.mention} {'do not get' if now else 'can get'} "
                                     "on the starboard. Those already there stay.")

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if payload.guild_id and not (payload.member and payload.member.bot):
            await self._tell(self.service.reacted(payload.channel_id, payload.message_id, str(payload.emoji)))

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        if payload.guild_id:
            await self._tell(self.service.reacted(payload.channel_id, payload.message_id, str(payload.emoji)))

    @commands.Cog.listener()
    async def on_raw_reaction_clear(self, payload: discord.RawReactionClearEvent):
        if payload.guild_id:
            await self._tell(self.service.reacted(payload.channel_id, payload.message_id))

    @commands.Cog.listener()
    async def on_raw_reaction_clear_emoji(self, payload: discord.RawReactionClearEmojiEvent):
        if payload.guild_id:
            await self._tell(self.service.reacted(payload.channel_id, payload.message_id, str(payload.emoji)))

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        await self._tell(self.service.edited(payload.message_id))

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self._tell(self.service.deleted([payload.message_id]))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self._tell(self.service.deleted(payload.message_ids))

    @commands.Cog.listener()
    async def on_disconnect(self):
        self.service.disconnected()

    @commands.Cog.listener()
    async def on_resumed(self):
        self.service.resumed()

    @commands.Cog.listener()
    async def on_ready(self):
        self.service.reconnected()

    @staticmethod
    async def _tell(work):
        try:
            await work
        except StarboardError:
            pass  # The plugin is stopping.
