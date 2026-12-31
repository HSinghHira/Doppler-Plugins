"""Slash commands and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import VerifierError
from .service import VerifierService
from .views import reply, report


class VerifierCog(commands.Cog):
    def __init__(self, service: VerifierService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
            return
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        await report(self.service, interaction, original)

    @app_commands.command(name="verify-panel", description="Post the verification panel in this channel")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def verify_panel(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.service.publish(interaction.channel, always_new=True)
        lines = ["✅ The verification panel is posted."]
        if result["warning"]:
            lines.append(f"⚠️ {result['warning']}")
        lines += [f"⚠️ {problem['text']}" for problem in await self.service.problems()]
        await reply(interaction, "\n".join(lines)[:2000])

    # The review role is checked when the command runs. Operators can show the
    # command to that role under Server Settings > Integrations.
    @app_commands.command(name="verify-member", description="Verify a member without the check")
    @app_commands.describe(member="Who to verify")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_roles=True)
    async def verify_member(self, interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.approve_as(interaction.user, member.id)
        await reply(interaction, f"✅ {member.mention} is verified.")

    # A VerifierError in the listeners means that the plugin is stopping. The
    # next start catches up with whatever was missed.

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return
        try:
            await self.service.joined(member)
        except VerifierError:
            pass

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        try:
            await self.service.left(member)
        except VerifierError:
            pass

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if after.bot or before.roles == after.roles:
            return
        try:
            await self.service.roles_changed(before, after)
        except VerifierError:
            pass
