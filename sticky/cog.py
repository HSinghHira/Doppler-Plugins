"""Slash commands, and the events that tell about new and deleted messages."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import StickyError
from .service import StickyService
from .spec import DEFAULTS, MAX_AFTER, MAX_TEXT, MAX_TITLE, MAX_WAIT, MIN_WAIT, excerpt


async def reply(interaction: discord.Interaction, content: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def explain(interaction: discord.Interaction, error: Exception, log):
    original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
    if isinstance(original, StickyError):
        await reply(interaction, f"❌ {original.message}")
    else:
        log.error("A Sticky Message command failed.", exc_info=original)
        await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")


def target(interaction: discord.Interaction, channel: discord.TextChannel | None) -> discord.TextChannel:
    """The chosen channel, or the current one, if whoever asks may manage its sticky message."""
    if not interaction.user.guild_permissions.manage_guild:
        raise StickyError("You need the Manage Server permission to do that.", 403)
    channel = channel or interaction.channel
    if not isinstance(channel, discord.TextChannel):
        raise StickyError("Sticky messages only work in text channels. Choose one with the `channel` option.")
    # The bot may be allowed more than whoever asks it.
    permissions = channel.permissions_for(interaction.user)
    if not (permissions.view_channel and permissions.send_messages):
        raise StickyError(f"You cannot write in #{channel.name} yourself.", 403)
    return channel


class WriteForm(discord.ui.Modal):
    """A form, because a command's option cannot have more than one line."""

    def __init__(self, service: StickyService, channel: discord.TextChannel, before: dict, options: dict):
        super().__init__(title="Sticky message", timeout=1800)
        self.service, self.channel, self.options = service, channel, options
        card = before["style"] == "card"
        self.heading = discord.ui.TextInput(
            label="Title (optional, makes it a card)", required=False, max_length=MAX_TITLE,
            default=before["title"] or None,
        )
        self.text = discord.ui.TextInput(
            label="Text", style=discord.TextStyle.paragraph, required=False, default=before["text"] or None,
            max_length=MAX_TEXT["card" if card else "text"],
        )
        self.add_item(self.heading)
        self.add_item(self.text)
        service.forms.add(self)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        # As it is now, because somebody may have changed it on the page while the form was open.
        sticky = self.service.stickies.get(self.channel.id)
        spec = (sticky.spec if sticky else DEFAULTS) | self.options
        title = self.heading.value.strip()
        style = "card" if title else spec["style"]
        saved = await self.service.busy(self.service.save(
            self.channel.id, {**spec, "style": style, "title": title, "text": self.text.value}))
        if saved["problem"]:
            await reply(interaction, f"⚠️ Saved, but it could not be posted: {saved['problem']}")
        elif not saved["enabled"]:
            await reply(interaction, "✅ Saved. It is turned off: use `/sticky on` to show it.")
        else:
            await reply(interaction, f"✅ The message now stays at the bottom of {self.channel.mention}.")

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await explain(interaction, error, self.service.log)


class StickyCog(commands.Cog):
    sticky = app_commands.Group(
        name="sticky", description="A message that stays at the bottom of a channel", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: StickyService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await explain(interaction, error, self.service.log)

    @sticky.command(name="write", description="Write or change the sticky message of a channel")
    @app_commands.describe(
        channel="Where it stays at the bottom. Otherwise this channel",
        messages="Move it down after this many new messages. At first 1",
        seconds="The shortest time between two moves. At first 10",
    )
    async def write(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None,
                    messages: app_commands.Range[int, 1, MAX_AFTER] | None = None,
                    seconds: app_commands.Range[int, MIN_WAIT, MAX_WAIT] | None = None):
        channel = target(interaction, channel)
        sticky = self.service.stickies.get(channel.id)
        options = {key: value for key, value in (("after", messages), ("wait", seconds)) if value is not None}
        await interaction.response.send_modal(
            WriteForm(self.service, channel, sticky.spec if sticky else DEFAULTS, options))

    @sticky.command(name="off", description="Take the sticky message out of a channel, but keep its text")
    @app_commands.describe(channel="Which channel. Otherwise this one")
    async def off(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None):
        await self._turn(interaction, channel, False)

    @sticky.command(name="on", description="Show a sticky message again that was turned off")
    @app_commands.describe(channel="Which channel. Otherwise this one")
    async def on(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None):
        await self._turn(interaction, channel, True)

    async def _turn(self, interaction: discord.Interaction, channel: discord.TextChannel | None, enabled: bool):
        channel = target(interaction, channel)
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.service.busy(self.service.turn(channel.id, enabled))
        if result["problem"]:
            await reply(interaction, f"⚠️ It is on, but could not be posted: {result['problem']}")
        else:
            await reply(interaction, f"✅ The sticky message in {channel.mention} is {'on' if enabled else 'off'}.")

    @sticky.command(name="delete", description="Delete the sticky message of a channel for good")
    @app_commands.describe(channel="Which channel. Otherwise this one")
    async def delete(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None):
        channel = target(interaction, channel)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.busy(self.service.delete(channel.id))
        await reply(interaction, f"✅ Deleted the sticky message of {channel.mention}.")

    @sticky.command(name="list", description="Show all sticky messages")
    async def show(self, interaction: discord.Interaction):
        if not interaction.user.guild_permissions.manage_guild:
            raise StickyError("You need the Manage Server permission to do that.", 403)
        lines = []
        for sticky in self.service.overview()["stickies"]:
            text = discord.utils.escape_markdown(excerpt(sticky["spec"], 60), ignore_links=False)
            line = f"{'🟢' if sticky['enabled'] else '⏸️'} <#{sticky['channel_id']}> {text}"
            if sticky["problem"]:
                line += f"\n-# ⚠️ {sticky['problem']}"
            lines.append(line)
        text, left = "", len(lines)
        for line in lines or ["There are none yet. Use `/sticky write` or the dashboard page."]:
            if len(text) + len(line) > 1900:
                text += f"\n… and {left} more on the dashboard page."
                break
            text, left = f"{text}\n{line}", left - 1
        await reply(interaction, text.strip())

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        self.service.wrote(message)

    # The raw events, because the others only cover messages the bot still remembers.
    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self._deleted(payload.channel_id, {payload.message_id})

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self._deleted(payload.channel_id, payload.message_ids)

    async def _deleted(self, channel_id: int, message_ids: set[int]):
        try:
            await self.service.busy(self.service.deleted(channel_id, message_ids))
        except StickyError:
            pass  # The plugin is stopping. The next start looks at the channel again.

    @commands.Cog.listener()
    async def on_ready(self):
        self.service.reconnected()
