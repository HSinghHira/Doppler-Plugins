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
MENU_ID = "tickets:menu"
REOPEN_ID = "tickets:reopen"
DELETE_ID = "tickets:delete"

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
        await _show_form(self.view.service, interaction, self.slot)


class _OpenMenu(discord.ui.Select):
    def __init__(self, categories: list[dict], placeholder: str):
        super().__init__(
            custom_id=MENU_ID,
            placeholder=placeholder or "Choose what your ticket is about",
            options=[
                discord.SelectOption(
                    label=category["label"], value=str(slot), emoji=category["emoji"] or None,
                    description=category["description"][:100] or None,
                )
                for slot, category in enumerate(categories)
            ],
        )

    async def callback(self, interaction: discord.Interaction):
        service = self.view.service
        try:
            await _show_form(service, interaction, int(self.values[0]))
        finally:
            await service.reset_menu(interaction.message.id)


async def _show_form(service: TicketService, interaction: discord.Interaction, slot: int):
    category = await service.check_can_open(interaction.user, slot, interaction.message.id)
    form = TicketForm(service, slot, interaction.message.id, category["label"])
    _waiting.add(form)
    await interaction.response.send_modal(form)


class PanelView(_TicketsView):
    """A panel's buttons or menu. Without a panel it listens for all of them."""

    def __init__(self, service: TicketService, panel: dict | None = None):
        super().__init__(service, timeout=None)
        if panel is None:
            for slot in range(MAX_CATEGORIES):
                self.add_item(_OpenButton(slot, f"Category {slot + 1}", None))
            self.add_item(_OpenMenu([{"label": "Any", "emoji": "", "description": ""}], ""))
        elif panel["style"] == "dropdown":
            self.add_item(_OpenMenu(panel["categories"], panel["placeholder"]))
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
        room = await self.service.open(
            interaction.user, self.slot, self.message_id, self.subject.value, self.description.value
        )
        await reply(interaction, f"✅ Your ticket is ready: {room.mention}")

    async def on_error(self, interaction, error):
        await report(self.service, interaction, error)


class TicketView(_TicketsView):
    """Claim and Close, on the first message of every ticket."""

    def __init__(self, service: TicketService):
        super().__init__(service, timeout=None)

    @discord.ui.button(label="Claim", emoji="🙋", style=discord.ButtonStyle.primary, custom_id=CLAIM_ID)
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button):
        await claim(self.service, interaction)

    @discord.ui.button(label="Close", emoji="🔒", style=discord.ButtonStyle.danger, custom_id=CLOSE_ID)
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        await ask_to_close(self.service, interaction)


class ClosedView(_TicketsView):
    """Reopen and Delete, on the message that says a ticket was closed."""

    def __init__(self, service: TicketService):
        super().__init__(service, timeout=None)

    @discord.ui.button(label="Reopen", emoji="🔓", style=discord.ButtonStyle.secondary, custom_id=REOPEN_ID)
    async def reopen(self, interaction: discord.Interaction, button: discord.ui.Button):
        await reopen(self.service, interaction)

    @discord.ui.button(label="Delete", emoji="🗑️", style=discord.ButtonStyle.danger, custom_id=DELETE_ID)
    async def delete(self, interaction: discord.Interaction, button: discord.ui.Button):
        await ask_to_delete(self.service, interaction)


# What the buttons and the /ticket commands both do.


async def claim(service: TicketService, interaction: discord.Interaction):
    ticket = await service.ticket_in(interaction.channel_id)
    await service.claim(ticket["id"], interaction.user)
    await interaction.response.send_message(
        f"🙋 {interaction.user.mention} claimed this ticket.", allowed_mentions=discord.AllowedMentions.none()
    )
    await service.show_state(ticket["id"])


async def ask_to_close(service: TicketService, interaction: discord.Interaction):
    ticket = await service.ticket_in(interaction.channel_id)
    if not await service.may_close(ticket, interaction.user):
        raise TicketError("Only the ticket's owner, support staff and administrators can close it.")
    confirmation = ConfirmClose(service, ticket["id"])
    _waiting.add(confirmation)
    await interaction.response.send_message(
        "Close this ticket? Nobody but staff can write in it afterwards.", view=confirmation, ephemeral=True
    )


async def reopen(service: TicketService, interaction: discord.Interaction, number: int | None = None):
    await interaction.response.defer(ephemeral=True, thinking=True)
    ticket = await service.ticket_in(interaction.channel_id, closed=True, number=number)
    await service.reopen_as(ticket["id"], interaction.user)
    await reply(interaction, f"✅ Ticket {ticket['id']} is open again: <#{ticket['thread_id']}>")
    await service.show_state(ticket["id"])


async def ask_to_delete(service: TicketService, interaction: discord.Interaction, number: int | None = None):
    ticket = await service.ticket_in(interaction.channel_id, closed=True, number=number)
    await service.check_can_delete(ticket, interaction.user)
    confirmation = ConfirmDelete(service, ticket["id"])
    _waiting.add(confirmation)
    kept = "A transcript is posted in the transcript channel first." if await service.saves_transcripts() else (
        "No transcript is saved, because no transcript channel is chosen."
    )
    await interaction.response.send_message(
        f"Delete ticket {ticket['id']} and its messages for good? {kept}", view=confirmation, ephemeral=True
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


class ConfirmDelete(_TicketsView):
    def __init__(self, service: TicketService, ticket_id: int):
        super().__init__(service, timeout=120)
        self.ticket_id = ticket_id

    @discord.ui.button(label="Delete ticket", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Deleting this ticket…", view=None)
        await self.service.delete_as(self.ticket_id, interaction.user)
        await reply(interaction, f"✅ Ticket {self.ticket_id} is deleted.")

    @discord.ui.button(label="Keep it", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="The ticket was not deleted.", view=None)
