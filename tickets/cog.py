"""Slash commands and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import TicketError
from .service import Actor, TicketService
from .views import ask_to_close, ask_to_delete, claim, reopen, reply, report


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
    @app_commands.describe(panel="Which panel, if there are several")
    async def ticket_panel(self, interaction: discord.Interaction, panel: app_commands.Range[int, 1] | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.service.publish(interaction.channel, panel, always_new=True)
        lines = ["✅ The ticket panel is posted."]
        if result["warning"]:
            lines.append(f"⚠️ {result['warning']}")
        lines += [f"⚠️ {problem['text']}" for problem in await self.service.problems()]
        await reply(interaction, "\n".join(lines)[:2000])

    @ticket_panel.autocomplete("panel")
    async def panel_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[int]]:
        try:
            panels = await self.service.panels()
        except TicketError:
            return []
        return [
            app_commands.Choice(name=panel["draft"]["name"], value=panel["id"])
            for panel in panels if current.casefold() in panel["draft"]["name"].casefold()
        ][:25]

    @ticket.command(name="claim", description="Claim this ticket")
    async def claim(self, interaction: discord.Interaction):
        await claim(self.service, interaction)

    @ticket.command(name="close", description="Close this ticket")
    async def close(self, interaction: discord.Interaction):
        await ask_to_close(self.service, interaction)

    @ticket.command(name="reopen", description="Reopen a closed ticket")
    @app_commands.describe(number="The ticket's number, when you are not in it")
    async def reopen(self, interaction: discord.Interaction, number: app_commands.Range[int, 1] | None = None):
        await reopen(self.service, interaction, number)

    @ticket.command(name="delete", description="Delete a closed ticket and its messages")
    @app_commands.describe(number="The ticket's number, when you are not in it")
    async def delete(self, interaction: discord.Interaction, number: app_commands.Range[int, 1] | None = None):
        await ask_to_delete(self.service, interaction, number)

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
        if not await self.service.is_staff(interaction.user, ticket["roles"]):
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
        await self._gone(payload.thread_id)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        await self._gone(channel.id)

    async def _gone(self, room_id: int):
        try:
            await self.service.thread_deleted(room_id)
        except TicketError:
            pass  # The plugin is stopping; the next start checks every ticket.
