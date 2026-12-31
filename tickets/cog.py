"""Slash commands and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import TicketError
from .service import Actor, TicketService
from .views import reply, report


class TicketsCog(commands.Cog):
    # Support staff often have no moderation permissions, so /ticket stays
    # visible and checks the support role itself. Doppler's operators can hide
    # it under Server Settings > Integrations.
    ticket = app_commands.Group(name="ticket", description="Manage the current ticket", guild_only=True)

    def __init__(self, service: TicketService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
            return
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        await report(self.service, interaction, original)

    @app_commands.command(name="ticket-panel", description="Post the ticket panel in this channel")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def ticket_panel(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.service.publish(interaction.channel, always_new=True)
        lines = ["✅ The ticket panel is posted."]
        if result["warning"]:
            lines.append(f"⚠️ {result['warning']}")
        lines += [f"⚠️ {problem['text']}" for problem in await self.service.problems()]
        await reply(interaction, "\n".join(lines)[:2000])

    @ticket.command(name="add", description="Add a member to this ticket")
    @app_commands.describe(member="Who to add")
    async def add(self, interaction: discord.Interaction, member: discord.Member):
        await self._change_member(interaction, member, add=True)

    @ticket.command(name="remove", description="Remove a member from this ticket")
    @app_commands.describe(member="Who to remove")
    async def remove(self, interaction: discord.Interaction, member: discord.Member):
        await self._change_member(interaction, member, add=False)

    async def _change_member(self, interaction: discord.Interaction, member: discord.Member, add: bool):
        await interaction.response.defer(ephemeral=True, thinking=True)
        ticket = await self.service.ticket_in(interaction.channel_id)
        if not await self.service.is_staff(interaction.user):
            raise TicketError("Only support staff and administrators can change who is in a ticket.", 403)
        await self.service.change_member(
            ticket, interaction.channel, member, Actor.of(interaction.user), add=add
        )
        await reply(interaction, f"✅ {member.mention} was {'added to' if add else 'removed from'} this ticket.")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.channel.id not in self.service.active_threads:
            return
        if self.service.bot.user and message.author.id == self.service.bot.user.id:
            return
        try:
            await self.service.message_sent(message.channel.id)
        except TicketError:
            pass  # The plugin is stopping.

    @commands.Cog.listener()
    async def on_raw_thread_delete(self, payload: discord.RawThreadDeleteEvent):
        try:
            await self.service.thread_deleted(payload.thread_id)
        except TicketError:
            pass  # The plugin is stopping; the next start checks every thread.
