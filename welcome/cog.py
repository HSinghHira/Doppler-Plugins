"""Slash commands and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import WelcomeError
from .service import WelcomeService


async def reply(interaction: discord.Interaction, content: str | None = None, **options):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(), **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class WelcomeCog(commands.Cog):
    welcome = app_commands.Group(
        name="welcome", description="Welcome and goodbye messages", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: WelcomeService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, WelcomeError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A Welcome command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    @welcome.command(name="status", description="Show what is posted where, and anything that is in the way")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, (await self.service.status())[:2000])

    @welcome.command(name="preview", description="Show a message as it would look for you. Only you can see it")
    @app_commands.describe(message="Which message to show")
    @app_commands.choices(message=[
        app_commands.Choice(name="Welcome", value="welcome"),
        app_commands.Choice(name="Goodbye", value="goodbye"),
        app_commands.Choice(name="Private welcome", value="private"),
    ])
    @app_commands.checks.has_permissions(manage_guild=True)
    async def preview(self, interaction: discord.Interaction, message: str = "welcome"):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, **await self.service.preview(message, interaction.user))

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if not member.bot:
            await self._handle(self.service.joined(member))

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if not member.bot:
            await self._handle(self.service.left(member))

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if not after.bot and (before.roles != after.roles or before.pending != after.pending):
            await self._handle(self.service.updated(before, after))

    async def _handle(self, work):
        try:
            await work
        except WelcomeError as error:
            # Newcomers stay on the list, so the background task or the next
            # start tries again.
            if not self.service.stopping:
                self.service.note_failure(error.message)
