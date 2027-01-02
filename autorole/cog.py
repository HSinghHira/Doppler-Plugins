"""Slash commands and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from .auto_setup import AutoSetup, explanation
from .auto_setup_command import show
from .service import AutoRoleError, AutoRoleService


async def reply(interaction: discord.Interaction, text: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(text[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class AutoRoleCog(commands.Cog):
    autorole = app_commands.Group(
        name="autorole", description="Roles that are given automatically", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: AutoRoleService, setup: AutoSetup):
        self.service, self.setup = service, setup

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, AutoRoleError):
            await reply(interaction, f"❌ {original.message}")
        elif text := explanation(original):
            await reply(interaction, f"❌ {text}")
        else:
            self.service.log.error("An Auto Role command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    @autorole.command(name="setup", description="Create the roles and check that the bot can give them, with buttons")
    @app_commands.describe(
        member_role="Use this role for new members instead of a new one", bot_role="Use this role for new bots",
        member_name="What the new role for members is called", bot_name="What the new role for bots is called")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def set_up(
            self, interaction: discord.Interaction, member_role: discord.Role | None = None,
            bot_role: discord.Role | None = None, member_name: app_commands.Range[str, 1, 100] | None = None,
            bot_name: app_commands.Range[str, 1, 100] | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        used = {key: role for key, role in (("member", member_role), ("bots", bot_role)) if role is not None}
        await show(self.setup, interaction, {"member": member_name, "bots": bot_name}, **used)

    @autorole.command(name="status", description="Show which roles are given, and anything that is in the way")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.status())

    @autorole.command(name="give-all", description="Give the roles to members who are already here")
    @app_commands.describe(confirm="Leave this out to see how many members it is about first")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def give_all(self, interaction: discord.Interaction, confirm: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.give_all(interaction.user.display_name, confirm))

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        await self._handle(member, self.service.joined(member))

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        await self._handle(member, self.service.left(member))

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if after.bot or (before.roles == after.roles and before.pending == after.pending):
            return
        await self._handle(after, self.service.updated(before, after))

    async def _handle(self, member, work):
        try:
            await work
        except AutoRoleError as error:
            # The background task tries again, as does the next start.
            if not self.service.stopping:
                self.service.log.warning("Member %s did not get their roles yet: %s", member.id, error.message)
