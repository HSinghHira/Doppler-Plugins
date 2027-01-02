"""Slash commands and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from .auto_setup import AutoSetup, explanation
from .auto_setup_command import show
from .service import ServerLogError, ServerLogService


async def reply(interaction: discord.Interaction, text: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(text[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class ServerLogCog(commands.Cog):
    serverlog = app_commands.Group(
        name="serverlog", description="The staff log of what changes in this server", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: ServerLogService, setup: AutoSetup):
        self.service, self.setup = service, setup

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, ServerLogError):
            await reply(interaction, f"❌ {original.message}")
        elif text := explanation(original):
            await reply(interaction, f"❌ {text}")
        else:
            self.service.log.error("A Server Log command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    @serverlog.command(name="setup", description="Create a private log channel and check its permissions, with buttons")
    @app_commands.describe(
        staff_role="Who can see the log, besides administrators", channel="Use this channel instead of a new one",
        name="What the new channel is called", category="Where the new channel goes")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def set_up(
            self, interaction: discord.Interaction, staff_role: discord.Role | None = None,
            channel: discord.TextChannel | None = None, name: app_commands.Range[str, 1, 100] | None = None,
            category: discord.CategoryChannel | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        used = {"log": channel} if channel else {"place": category} if category else {}
        await show(self.setup, interaction, {"log": name}, staff=staff_role, **used)

    @serverlog.command(name="status", description="Show what is logged, and anything that is in the way")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.status())

    @serverlog.command(name="test", description="Send a test entry to the log channel")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def test(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.test(interaction.user))

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        self.service.trail.add(entry)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        await self.service.member_joined(member)

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent):
        # Unlike on_member_remove, this also comes for members Doppler had not loaded yet.
        await self.service.member_left(payload.user)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        await self.service.member_changed(before, after)

    @commands.Cog.listener()
    async def on_user_update(self, before: discord.User, after: discord.User):
        await self.service.user_changed(before, after)

    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role):
        await self.service.role_created(role)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role):
        await self.service.role_deleted(role)

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role):
        await self.service.role_changed(before, after)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        await self.service.channel_created(channel)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        await self.service.channel_deleted(channel)

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel):
        await self.service.channel_changed(before, after)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ):
        await self.service.voice_changed(member, before, after)
