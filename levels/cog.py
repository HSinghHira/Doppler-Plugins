"""Slash commands, the leaderboard in Discord, and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from .curve import MAX_LEVEL, MAX_XP
from .errors import LevelsError
from .messages import plain, short
from .service import LevelsService

PER_PAGE = 10


async def reply(interaction: discord.Interaction, content: str | None = None, **options):
    """Answer whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    options.setdefault("ephemeral", True)
    try:
        await send(content, allowed_mentions=discord.AllowedMentions.none(), **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class Board(discord.ui.View):
    """The leaderboard, with buttons to turn its pages."""

    def __init__(self, service: LevelsService, interaction: discord.Interaction, page: int):
        super().__init__(timeout=180)
        self.service, self.origin, self.page = service, interaction, page
        self.pages = 1
        service.boards.add(self)

    def stop(self):
        self.service.boards.discard(self)
        super().stop()

    async def embed(self) -> discord.Embed:
        board = await self.service.leaderboard((self.page - 1) * PER_PAGE, PER_PAGE)
        self.pages = max(1, -(-board["total"] // PER_PAGE))
        if self.page > self.pages:
            self.page = self.pages
            board = await self.service.leaderboard((self.page - 1) * PER_PAGE, PER_PAGE)
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = [
            f"{medals.get(entry['rank'], '**#' + str(entry['rank']) + '**')} {plain(entry['name'])}\n"
            f"-# Level {entry['level']} · {short(entry['xp'])} XP · {short(entry['messages'])} messages"
            for entry in board["members"]
        ]
        embed = discord.Embed(
            title="🏆 Leaderboard", color=0x4F46E5,
            description="\n".join(lines) or "Nobody has earned XP yet. Start chatting!",
        )
        embed.set_footer(text=f"Page {self.page} of {self.pages}")
        self.previous.disabled, self.next.disabled = self.page <= 1, self.page >= self.pages
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.origin.user.id:
            return True
        await reply(interaction, "Use `/levels` to turn the pages yourself.")
        return False

    async def _turn(self, interaction: discord.Interaction, by: int):
        self.page += by
        await interaction.response.edit_message(embed=await self.embed(), view=self)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, _):
        await self._turn(interaction, -1)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, _):
        await self._turn(interaction, 1)

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        if isinstance(error, LevelsError):
            await reply(interaction, f"❌ {error.message}")
        else:
            self.service.log.error("The leaderboard failed.", exc_info=error)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    async def on_timeout(self):
        self.service.boards.discard(self)
        try:
            await self.origin.edit_original_response(view=None)
        except discord.HTTPException:
            pass  # The message was deleted.


class LevelsCog(commands.Cog):
    rewards = app_commands.Group(
        name="level-reward", description="Roles that members get at a level", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: LevelsService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, app_commands.CommandOnCooldown):
            await reply(interaction, f"❌ Try again in {round(original.retry_after) + 1} seconds.")
        elif isinstance(original, LevelsError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A Levels command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    # ---------------------------------------------------------------- members

    @app_commands.command(name="rank", description="Show your level, or somebody else's")
    @app_commands.describe(member="Whose level to show")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(3, 30)
    async def rank(self, interaction: discord.Interaction, member: discord.Member | None = None):
        await interaction.response.defer(thinking=True)
        await reply(interaction, ephemeral=False, **await self.service.rank_card(member or interaction.user))

    @app_commands.command(name="levels", description="Show the server's leaderboard")
    @app_commands.describe(page="Which page to start on")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(3, 30)
    async def levels(self, interaction: discord.Interaction, page: app_commands.Range[int, 1, 100_000] = 1):
        await interaction.response.defer(thinking=True)
        board = Board(self.service, interaction, page)
        try:
            embed = await board.embed()
        except BaseException:
            board.stop()
            raise
        if board.pages > 1:
            await reply(interaction, embed=embed, view=board, ephemeral=False)
        else:
            board.stop()
            await reply(interaction, embed=embed, ephemeral=False)

    # ------------------------------------------------------------------ staff

    async def _change(self, interaction, member, action: str, amount: int):
        await interaction.response.defer(ephemeral=True, thinking=True)
        now = await self.service.change_xp(member, action, amount)
        await reply(interaction, f"✅ {member.mention} now has {now['xp']:,} XP and is level {now['level']}.")

    @app_commands.command(name="give-xp", description="Give a member XP. Their role rewards follow")
    @app_commands.describe(member="Who gets it", amount="How much XP")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def give(
        self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, MAX_XP]
    ):
        await self._change(interaction, member, "give", amount)

    @app_commands.command(name="remove-xp", description="Take XP from a member. Their role rewards follow")
    @app_commands.describe(member="Who loses it", amount="How much XP")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def remove(
        self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, MAX_XP]
    ):
        await self._change(interaction, member, "remove", amount)

    @rewards.command(name="add", description="Give a role to members who reach a level")
    @app_commands.describe(level="The level", role="The role")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def reward_add(
        self, interaction: discord.Interaction, level: app_commands.Range[int, 1, MAX_LEVEL], role: discord.Role
    ):
        user = interaction.user
        if role >= user.top_role and user.id != interaction.guild.owner_id:
            raise LevelsError("You can only add roles below your own highest role.")
        await self.service.set_reward(role, level)
        problem = self.service.role_problem(interaction.guild, role)
        text = f"✅ Members get {role.mention} at level {level}."
        await reply(interaction, f"{text}\n⚠️ {problem}" if problem else text)

    @rewards.command(name="remove", description="Stop giving a role. Members who have it keep it")
    @app_commands.describe(role="The role")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def reward_remove(self, interaction: discord.Interaction, role: discord.Role):
        await self.service.remove_reward(role.id)
        await reply(interaction, f"✅ {role.mention} is no longer a reward.")

    @rewards.command(name="list", description="Show the role rewards, and anything that is in the way")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def reward_list(self, interaction: discord.Interaction):
        lines = [f"**Level {level}:** <@&{role_id}>" for role_id, level in self.service.rewards.items()]
        overview = await self.service.overview()
        lines = lines or ["There are no role rewards yet."]
        lines += [f"⚠️ {problem}" for problem in overview["problems"]]
        text = "\n".join(lines)
        await reply(interaction, text if len(text) <= 2000 else text[:1999] + "…")

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        person = message.author
        if message.guild is None or person.bot or message.webhook_id or not hasattr(person, "roles"):
            return
        if message.type in (discord.MessageType.default, discord.MessageType.reply):
            await self._handle(self.service.chatted(message))

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if not member.bot:
            await self._handle(self.service.arrived(member, True))

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        gained = {role.id for role in after.roles} - {role.id for role in before.roles}
        if after.bot or not (gained - set(self.service.rewards) or (before.pending and not after.pending)):
            return
        await self._handle(self.service.arrived(after, False))

    async def _handle(self, work):
        try:
            await work
        except LevelsError:
            pass  # The plugin is stopping.
