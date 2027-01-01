"""Slash commands, and noticing what people do with the channels."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import StatsError
from .names import MAX_TEMPLATE
from .service import StatsService
from .stats import KINDS, PRESETS

KIND_CHOICES = [app_commands.Choice(name=about.name, value=kind) for kind, about in KINDS.items()]
PRESET_CHOICES = [
    app_commands.Choice(name=f"{name}: {', '.join(KINDS[kind].name.lower() for kind in kinds)}", value=preset)
    for preset, (name, kinds) in PRESETS.items()
]
Name = app_commands.Range[str, 1, MAX_TEMPLATE]


async def reply(interaction: discord.Interaction, content: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def plain(text: str) -> str:
    return discord.utils.escape_markdown(text, ignore_links=False)


async def begin(interaction: discord.Interaction) -> str:
    """Check who asks, and give Discord time. Returns the reason for the server's audit log."""
    if not interaction.user.guild_permissions.manage_channels:
        raise StatsError("You need Manage Channels for this.", 403)
    await interaction.response.defer(ephemeral=True, thinking=True)
    return f"asked by {interaction.user}"


class StatsCog(commands.Cog):
    stats = app_commands.Group(
        name="server-stats", description="Voice channels that show numbers about the server",
        guild_only=True, default_permissions=discord.Permissions(manage_channels=True),
    )

    def __init__(self, service: StatsService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, StatsError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A Server Stats command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before, after):
        await self._follow(self.service.renamed(before, after))

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        await self._follow(self.service.deleted(channel))

    @staticmethod
    async def _follow(change):
        try:
            await change
        except StatsError:
            pass  # The plugin is stopping. The next start looks at every channel again.

    @stats.command(name="setup", description="Create a set of counters with one command")
    @app_commands.describe(template="Which counters to create. Existing ones stay")
    @app_commands.choices(template=PRESET_CHOICES)
    async def setup(self, interaction: discord.Interaction, template: str):
        made = await self.service.setup(template, await begin(interaction))
        await reply(interaction, "✅ Created " + ", ".join(plain(name) for name in made)
                    + ". Rename a channel in Discord to change its text; the number stays.")

    @stats.command(name="add", description="Create one counter")
    @app_commands.describe(
        statistic="What to count", role="Only for 'Members with a role'",
        name="The channel's name, with {count} where the number should be",
    )
    @app_commands.choices(statistic=KIND_CHOICES)
    async def add(self, interaction: discord.Interaction, statistic: str, role: discord.Role | None = None,
                  name: Name | None = None):
        by = await begin(interaction)
        if name is not None and "{count}" not in name:
            name = f"{name}: {{count}}"
        made = await self.service.add(statistic, role.id if role else 0, name, by)
        await reply(interaction, f"✅ Created {plain(made)}.")

    @stats.command(name="remove", description="Delete a counter and its channel")
    @app_commands.describe(channel="The counter to delete")
    async def remove(self, interaction: discord.Interaction, channel: discord.VoiceChannel):
        by = await begin(interaction)
        await reply(interaction, f"✅ Deleted {plain(await self.service.remove_channel(channel.id, by))}.")

    @stats.command(name="remove-all", description="Delete all counters and their channels")
    @app_commands.describe(confirm="Choose True to go ahead")
    async def remove_all(self, interaction: discord.Interaction, confirm: bool = False):
        by = await begin(interaction)
        if not confirm:
            number = len(await self.service.describe())
            await reply(interaction, f"This deletes {number} counters and their channels. "
                                     "Run it again with `confirm` set to True to go ahead.")
            return
        await reply(interaction, f"✅ Deleted {await self.service.remove_all(by)} counters.")

    @stats.command(name="status", description="Show all counters and any problems")
    async def status(self, interaction: discord.Interaction):
        await begin(interaction)
        overview = await self.service.overview()
        if not overview["connected"]:
            raise StatsError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        lines = [f"⚠️ {problem}" for problem in overview["trouble"]]
        for counter in overview["counters"]:
            line = f"**{plain(counter['name'])}** – {counter['label']}"
            if counter["problem"]:
                line += f"\n⚠️ {plain(counter['problem'])}"
            elif counter["next"]:
                line += f"\nBecomes {plain(counter['next'])} with the next update"
            lines.append(line)
        if not overview["counters"]:
            lines.append("There are no counters yet. Create some with `/server-stats setup`.")
        else:
            lines.append(f"Updated every {overview['interval']} minutes.")
        await reply(interaction, "\n".join(lines))
