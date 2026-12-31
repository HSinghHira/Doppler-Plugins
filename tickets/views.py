"""Buttons and the ticket form.

Panel and ticket buttons have fixed custom ids and look everything up when they
are pressed, so they keep working after a restart or reload.
"""

import weakref

import discord

from .errors import TicketError
from .panel import MAX_CATEGORIES
from .service import MAX_FORM_TEXT, MAX_SUBJECT, TicketService

OPEN_ID = "tickets:open:{slot}"
CLAIM_ID = "tickets:claim"
CLOSE_ID = "tickets:close"

# Forms and confirmations that are still waiting for someone. Doppler does not
# know about these, so the plugin stops them when it unloads.
_waiting: weakref.WeakSet = weakref.WeakSet()


def stop_waiting():
    for item in list(_waiting):
        item.stop()
    _waiting.clear()


async def reply(interaction: discord.Interaction, text: str):
    """Answer privately, whether or not the interaction was answered before."""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        else:
            await interaction.response.send_message(
                text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
            )
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def report(service: TicketService, interaction: discord.Interaction, error: Exception):
    if isinstance(error, TicketError):
        await reply(interaction, f"❌ {error.message}")
        return
    service.log.error("A ticket action failed.", exc_info=error)
    await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")


class _TicketsView(discord.ui.View):
    def __init__(self, service: TicketService, timeout: float | None):
        super().__init__(timeout=timeout)
        self.service = service

    async def on_error(self, interaction, error, item):
        await report(self.service, interaction, error)


class _OpenButton(discord.ui.Button):
    def __init__(self, slot: int, label: str, emoji: str | None):
        super().__init__(
            label=label, emoji=emoji, style=discord.ButtonStyle.secondary, custom_id=OPEN_ID.format(slot=slot)
        )
        self.slot = slot

    async def callback(self, interaction: discord.Interaction):
        service = self.view.service
        category = await service.check_can_open(interaction.user, self.slot, interaction.message.id)
        form = TicketForm(service, self.slot, interaction.message.id, category["label"])
        _waiting.add(form)
        await interaction.response.send_modal(form)


class PanelView(_TicketsView):
    """The panel's buttons. Without a panel it listens for every possible slot."""

    def __init__(self, service: TicketService, panel: dict | None = None):
        super().__init__(service, timeout=None)
        if panel is None:
            for slot in range(MAX_CATEGORIES):
                self.add_item(_OpenButton(slot, f"Category {slot + 1}", None))
        else:
            for slot, category in enumerate(panel["categories"]):
                self.add_item(_OpenButton(slot, category["label"], category["emoji"] or None))


class TicketForm(discord.ui.Modal):
    subject = discord.ui.TextInput(label="Subject", max_length=MAX_SUBJECT)
    description = discord.ui.TextInput(
        label="Description", style=discord.TextStyle.paragraph, max_length=MAX_FORM_TEXT
    )

    def __init__(self, service: TicketService, slot: int, message_id: int, category: str):
        super().__init__(title=category[:45], timeout=1800)
        self.service = service
        self.slot = slot
        self.message_id = message_id

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        thread = await self.service.open(
            interaction.user, self.slot, self.message_id, self.subject.value, self.description.value
        )
        await reply(interaction, f"✅ Your ticket is ready: {thread.mention}")

    async def on_error(self, interaction, error):
        await report(self.service, interaction, error)


class TicketView(_TicketsView):
    """Claim and Close, on the first message of every ticket."""

    def __init__(self, service: TicketService):
        super().__init__(service, timeout=None)

    @discord.ui.button(label="Claim", emoji="🙋", style=discord.ButtonStyle.primary, custom_id=CLAIM_ID)
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button):
        ticket = await self.service.ticket_in(interaction.channel_id)
        await self.service.claim(ticket["id"], interaction.user)
        await interaction.response.send_message(
            f"🙋 {interaction.user.mention} claimed this ticket.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @discord.ui.button(label="Close", emoji="🔒", style=discord.ButtonStyle.danger, custom_id=CLOSE_ID)
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        ticket = await self.service.ticket_in(interaction.channel_id)
        if not await self.service.may_close(ticket, interaction.user):
            raise TicketError("Only the ticket's owner, support staff and administrators can close it.")
        confirmation = ConfirmClose(self.service, ticket["id"])
        _waiting.add(confirmation)
        await interaction.response.send_message(
            "Close this ticket? The thread will be locked and archived.", view=confirmation, ephemeral=True
        )


class ConfirmClose(_TicketsView):
    def __init__(self, service: TicketService, ticket_id: int):
        super().__init__(service, timeout=120)
        self.ticket_id = ticket_id

    @discord.ui.button(label="Close ticket", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        # Answered first: once the thread is locked and archived, a late
        # answer could fail or open it again.
        await interaction.response.edit_message(content="Closing this ticket…", view=None)
        await self.service.close_as(self.ticket_id, interaction.user)

    @discord.ui.button(label="Keep open", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="The ticket stays open.", view=None)
