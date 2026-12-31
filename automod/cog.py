"""Slash commands and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from .service import EDIT_AGE, AutoModError, AutoModService


async def reply(interaction: discord.Interaction, text: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(text[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class AutoModCog(commands.Cog):
    automod = app_commands.Group(
        name="automod", description="Filters for spam, invite links and banned words", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: AutoModService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, AutoModError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("An AutoMod command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    @automod.command(name="status", description="Show the filters, and anything that keeps them from working")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.status())

    @automod.command(name="test", description="Check whether a text would be removed, without posting it")
    @app_commands.describe(text="The text to check for banned words and invite links")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def test(self, interaction: discord.Interaction, text: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.test(text))

    @automod.command(name="ignore", description="Choose a channel or category that AutoMod leaves alone")
    @app_commands.describe(
        channel="The channel, or a category for all channels in it",
        ignored="Set this to False to check the channel again",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def ignore(self, interaction: discord.Interaction, channel: discord.abc.GuildChannel, ignored: bool = True):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.ignore(channel, ignored))

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        await self.service.check(message)

    # The raw event, because the other one only covers messages the bot still remembers.
    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        edited_at = payload.message.edited_at
        if edited_at is not None and (discord.utils.utcnow() - edited_at).total_seconds() < EDIT_AGE:
            await self.service.check(payload.message, edited=True)
