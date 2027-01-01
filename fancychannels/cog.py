"""Slash commands."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import ChannelError
from .fonts import FONTS, dress
from .names import MAX_EMOJI, MAX_SEPARATOR, MAX_TEXT
from .service import KINDS, NO_SEPARATOR, ChannelService, separator_choices

KIND_CHOICES = [app_commands.Choice(name=name, value=kind) for kind, name in KINDS.items()]
FONT_CHOICES = [app_commands.Choice(name=f"{name}: {dress('Abc', font)}", value=font)
                for font, (name, _) in FONTS.items()]
MOST_SUGGESTIONS = 25

Name = app_commands.Range[str, 1, MAX_TEXT]
Emoji = app_commands.Range[str, 1, MAX_EMOJI]


async def reply(interaction: discord.Interaction, content: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def change(look: dict, **parts: str | None) -> dict:
    """The look with the parts that were given."""
    if parts.get("separator") == NO_SEPARATOR:
        parts["separator"] = ""
    return {**look, **{key: value for key, value in parts.items() if value is not None}}


class ChannelsCog(commands.Cog):
    channels = app_commands.Group(
        name="fancy-channel", description="Channels and categories with an emoji, a separator and fancy letters",
        guild_only=True, default_permissions=discord.Permissions(manage_channels=True),
    )

    def __init__(self, service: ChannelService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, ChannelError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A Fancy Channels command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    async def suggest_separator(self, interaction: discord.Interaction, current: str):
        found = [(value, label) for value, label in separator_choices() if current in label or current == value]
        if current and len(current) <= MAX_SEPARATOR and all(value != current for value, _ in found):
            found.insert(0, (current, f"Your own: {current}"))
        return [app_commands.Choice(name=label, value=value) for value, label in found[:MOST_SUGGESTIONS]]

    # Who may do what is checked by the service, because it differs between categories.

    @channels.command(name="create", description="Create a channel or category with a fancy name")
    @app_commands.describe(
        name="The name in normal letters", emoji="Shown first, such as 📢", separator="Between the emoji and the name",
        letters="What the letters look like", type="What to create. A text channel, if you choose nothing",
        category="Where to put it",
    )
    @app_commands.choices(letters=FONT_CHOICES, type=KIND_CHOICES)
    @app_commands.autocomplete(separator=suggest_separator)
    async def create(self, interaction: discord.Interaction, name: Name, emoji: Emoji | None = None,
                     separator: str | None = None, letters: str | None = None, type: str = "text",
                     category: discord.CategoryChannel | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        look = change(await self.service.standard(), text=name, emoji=emoji, separator=separator, font=letters)
        channel = await self.service.create(
            look, type, category.id if category else None, f"asked by {interaction.user}", interaction.user
        )
        await reply(interaction, f"✅ Created {channel.mention}.")

    @channels.command(name="rename", description="Give a channel or category a fancy name")
    @app_commands.describe(
        channel="What to rename", name="The new name in normal letters. The old one stays, if you leave this out",
        emoji="Shown first, such as 📢", separator="Between the emoji and the name",
        letters="What the letters look like",
    )
    @app_commands.choices(letters=FONT_CHOICES)
    @app_commands.autocomplete(separator=suggest_separator)
    async def rename(self, interaction: discord.Interaction, channel: discord.abc.GuildChannel,
                     name: Name | None = None, emoji: Emoji | None = None, separator: str | None = None,
                     letters: str | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        look = change(self.service.look_of(channel), text=name, emoji=emoji, separator=separator, font=letters)
        changed, before = await self.service.rename(
            channel.id, look, f"asked by {interaction.user}", interaction.user
        )
        before = discord.utils.escape_markdown(before, ignore_links=False)
        await reply(interaction, f"✅ {before} is now {changed.mention}.")
