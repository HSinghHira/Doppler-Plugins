"""Slash commands."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import GamesError
from .service import GamesService


async def reply(interaction: discord.Interaction, content: str = "", **options):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    if content:   # A layout cannot have any.
        options["content"] = content
    try:
        await send(ephemeral=True, allowed_mentions=discord.AllowedMentions.none(), **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class GamesCog(commands.Cog):
    def __init__(self, service: GamesService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, GamesError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A Free Games command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    @app_commands.command(name="free-games", description="Show the games that are free right now")
    @app_commands.guild_only()
    async def show(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, view=await self.service.busy(self.service.show()))

    @app_commands.command(name="free-games-post", description="Post today's free games in the chosen channel now")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def post(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, f"✅ Posted in #{await self.service.busy(self.service.post())}.")
