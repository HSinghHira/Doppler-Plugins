"""Slash commands, and the messages that make up the game."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import CountingError
from .service import MAX_NEXT, CountingService


async def reply(interaction: discord.Interaction, content: str | None = None, **options):
    """Answer whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    options.setdefault("ephemeral", True)
    try:
        await send(content, allowed_mentions=discord.AllowedMentions.none(), **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def plain(name: str) -> str:
    """A name that cannot format text or turn into a link."""
    return discord.utils.escape_markdown(" ".join(name.split()), ignore_links=False).replace("/", "/\u200b")


class CountingCog(commands.Cog):
    counting = app_commands.Group(name="counting", description="The counting game", guild_only=True)
    staff = app_commands.Group(
        name="counting-admin", description="Manage the counting game", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: CountingService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, CountingError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A Counting command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    async def _begin(self, interaction: discord.Interaction) -> bool:
        """Give Discord time. Returns whether the answer is private, which it is where people count."""
        private = interaction.channel_id == (await self.service.config())["channel_id"]
        await interaction.response.defer(ephemeral=private, thinking=True)
        return private

    # ---------------------------------------------------------------- members

    @counting.command(name="status", description="Show the next number, the record and the rules")
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        overview = await self.service.overview()
        if not overview["connected"]:
            raise CountingError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        lines = [f"🔢 The next number is **{overview['next']:,}**. The record is **{overview['record']:,}**."]
        if overview["last"]:
            lines.append(f"The last number was written by {plain(overview['last'])}.")
        if overview["chances"]:
            lines.append(f"Second chances left: {overview['chances']['left']} of {overview['chances']['total']}")
        lines += ["", *(f"- {line}" for line in overview["rules"])]
        if interaction.permissions.manage_guild:
            lines += [f"⚠️ {problem}" for problem in overview["problems"]]
        await reply(interaction, "\n".join(lines)[:2000])

    @counting.command(name="top", description="Show who counted the most numbers")
    async def top(self, interaction: discord.Interaction):
        private = await self._begin(interaction)
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = [
            f"{medals.get(entry['rank'], '**#' + str(entry['rank']) + '**')} {plain(entry['name'])}\n"
            f"-# {entry['counted']:,} counted · {entry['mistakes']:,} wrong"
            for entry in await self.service.leaderboard()
        ]
        embed = discord.Embed(title="🔢 Best counters", color=0x4F46E5,
                              description="\n".join(lines) or "Nobody has counted yet. Start with 1!")
        await reply(interaction, embed=embed, ephemeral=private)

    @counting.command(name="stats", description="Show how you are doing, or somebody else")
    @app_commands.describe(member="Whose numbers to show")
    async def stats(self, interaction: discord.Interaction, member: discord.Member | None = None):
        private = await self._begin(interaction)
        try:
            entry = await self.service.standing(member or interaction.user)
        except CountingError as error:
            await reply(interaction, error.message, ephemeral=private)
            return
        right = 100 * entry["counted"] // ((entry["counted"] + entry["mistakes"]) or 1)
        await reply(
            interaction, f"🔢 **{plain(entry['name'])}** is #{entry['rank']} with {entry['counted']:,} counted and "
            f"{entry['mistakes']:,} wrong ({right}% right). Highest number: {entry['highest']:,}", ephemeral=private,
        )

    # ------------------------------------------------------------------ staff

    @staff.command(name="set", description="Go on from another number, for example to undo a mistake")
    @app_commands.describe(number="The number that has to come next")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def set(self, interaction: discord.Interaction, number: app_commands.Range[int, 1, MAX_NEXT]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        done = await self.service.set_next(number)
        text = f"✅ The next number is **{done['next']:,}**."
        if not done["told"]:
            text += f"\n⚠️ The channel was not told. {self.service.failure or ''}"
        await reply(interaction, text)

    @staff.command(name="rules", description="Post the rules of the game in the counting channel")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def rules(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, f"✅ Posted in #{await self.service.post_rules()}.")

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is not None and not message.author.bot and not message.webhook_id \
                and hasattr(message.author, "guild_permissions"):
            await self._handle(self.service.wrote(message))

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        # Discord also sends this without content, for example when it adds a link's preview.
        if (content := payload.data.get("content")) is not None:
            await self._handle(self.service.lost({payload.message_id}, content))

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self._handle(self.service.lost({payload.message_id}))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self._handle(self.service.lost(payload.message_ids))

    @commands.Cog.listener()
    async def on_disconnect(self):
        self.service.interrupted()

    @commands.Cog.listener()
    async def on_ready(self):
        await self._handle(self.service.look())

    @staticmethod
    async def _handle(work):
        try:
            await work
        except CountingError:
            pass  # The plugin is stopping.
