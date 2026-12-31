"""Slash commands."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import AlertError
from .service import AlertService


async def reply(interaction: discord.Interaction, content: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class AlertsCog(commands.Cog):
    alerts = app_commands.Group(
        name="alerts", description="Announcements of new videos, streams and posts", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: AlertService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, AlertError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A Social Alerts command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    @alerts.command(name="list", description="Show what is followed, and anything that is in the way")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def show(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.busy(self.service.status()))

    @alerts.command(name="add", description="Follow an account, a podcast, a game or a feed")
    @app_commands.describe(
        link="The address of the channel, account, game, podcast or RSS feed",
        channel="Where to announce it", notify="A role to notify",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def add(self, interaction: discord.Interaction, link: str, channel: discord.TextChannel,
                  notify: discord.Role | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        mention = "none"
        if notify is not None:
            # Otherwise the bot would notify people for somebody who may not do so.
            if not notify.mentionable and not channel.permissions_for(interaction.user).mention_everyone:
                raise AlertError("You need the Mention Everyone permission to notify that role.")
            mention = "everyone" if notify.is_default() else str(notify.id)
        found = await self.service.busy(
            self.service.add(link, {"channel_id": str(channel.id), "mention": mention})
        )
        name = discord.utils.escape_markdown(found["name"], ignore_links=False)
        where = f"({found['platform']}) will appear in {channel.mention}"
        await reply(interaction, f"✅ New posts from **{name}** {where}.")

    @alerts.command(name="remove", description="Stop following something")
    @app_commands.describe(number="Its number in /alerts list")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def remove(self, interaction: discord.Interaction, number: app_commands.Range[int, 1, 2**31]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        name = discord.utils.escape_markdown(
            await self.service.busy(self.service.delete(number)), ignore_links=False
        )
        await reply(interaction, f"✅ **{name}** is not followed any more.")

    @alerts.command(name="test", description="Post the newest item in its channel, without notifying anybody")
    @app_commands.describe(number="Its number in /alerts list")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def test(self, interaction: discord.Interaction, number: app_commands.Range[int, 1, 2**31]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, f"✅ {await self.service.busy(self.service.test(number))}")
