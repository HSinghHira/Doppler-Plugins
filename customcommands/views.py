"""Buttons and the form that the commands show."""

import asyncio
import time

import discord

from .clearing import Job
from .messages import NO_MENTIONS
from .spec import MAX_DESCRIPTION, MAX_NAME, MAX_TEXT

ANSWERABLE = 14 * 60      # Discord lets the bot change its answer for 15 minutes.


class _View(discord.ui.View):
    """Knows the service, so that it stops waiting when the plugin stops."""

    def __init__(self, service, timeout: float):
        super().__init__(timeout=timeout)
        self.service = service
        service.views.add(self)

    def stop(self):
        self.service.views.discard(self)
        super().stop()

    async def on_timeout(self):
        self.service.views.discard(self)


class ConfirmClear(_View):
    def __init__(self, cog, job: Job):
        super().__init__(cog.service, 120)
        self.cog, self.job = cog, job

    async def on_error(self, interaction: discord.Interaction, error: Exception, item):
        await self.cog._failed(interaction, error)

    @discord.ui.button(label="Delete them", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button):
        self.stop()
        await interaction.response.defer()
        await StopClear.begin(self.service, self.job, interaction)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Nothing was deleted.", view=None)


class StopClear(_View):
    """The progress of a running job, with a button to stop it."""

    def __init__(self, service, job: Job, interaction: discord.Interaction):
        super().__init__(service, ANSWERABLE)
        self.job, self.interaction, self.until = job, interaction, time.monotonic() + ANSWERABLE
        self._editing = asyncio.Lock()       # So that the result is never replaced by earlier progress.
        job.report = self.refresh

    @classmethod
    async def begin(cls, service, job: Job, interaction: discord.Interaction):
        service.clear(job)
        await cls(service, job, interaction).refresh()

    async def refresh(self):
        async with self._editing:
            over = self.job.state != "running"
            if over:
                self.stop()
            if time.monotonic() > self.until:
                return
            try:
                await self.interaction.edit_original_response(
                    content=self.job.summary(), view=None if over else self, allowed_mentions=NO_MENTIONS
                )
            except (discord.HTTPException, OSError, TimeoutError):
                pass   # The dashboard page and the log channel tell it as well.

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.secondary)
    async def halt(self, interaction: discord.Interaction, button):
        await interaction.response.defer()
        if self.job.state == "running":
            self.service.clearing.stop(self.job.channel.id)


class CommandForm(discord.ui.Modal):
    """Name, description and answer. Everything else of the command stays as it is."""

    def __init__(self, cog, command_id: int | None, values: dict):
        super().__init__(title="Edit command" if command_id else "New command", timeout=15 * 60)
        self.cog, self.command_id, self.values = cog, command_id, values
        self.name = discord.ui.TextInput(
            label="Name", default=values.get("name"), placeholder="server-ip", max_length=MAX_NAME + 1)
        self.description = discord.ui.TextInput(
            label="Description", default=values.get("description") or None, required=False,
            placeholder="Shown next to the name in Discord", max_length=MAX_DESCRIPTION)
        self.answer = discord.ui.TextInput(
            label="Answer", style=discord.TextStyle.paragraph, default=values.get("text") or None,
            placeholder="You can use {user}, {member}, {input}, {server}, {members} and {channel}.",
            max_length=MAX_TEXT[values.get("style", "text")], required=values.get("style") != "card")
        for field in (self.name, self.description, self.answer):
            self.add_item(field)
        cog.service.views.add(self)

    def stop(self):
        self.cog.service.views.discard(self)
        super().stop()

    async def on_timeout(self):
        self.cog.service.views.discard(self)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.save(interaction, self.command_id, {
            **self.values, "name": self.name.value, "description": self.description.value, "text": self.answer.value,
        })

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await self.cog._failed(interaction, error)
