"""Slash commands and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import InviteTrackerError
from .messages import amount, plain
from .service import MAX_INVITES, InviteService

PER_PAGE = 10


async def reply(interaction: discord.Interaction, content: str | None = None, **options):
    """Answer whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    options.setdefault("ephemeral", True)
    try:
        await send(content, allowed_mentions=discord.AllowedMentions.none(), **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class InvitesCog(commands.Cog):
    admin = app_commands.Group(
        name="invite-admin", description="Look into and correct who invited whom", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )
    rewards = app_commands.Group(
        name="invite-reward", description="Roles that members get for inviting people", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: InviteService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, app_commands.CommandOnCooldown):
            await reply(interaction, f"❌ Try again in {round(original.retry_after) + 1} seconds.")
        elif isinstance(original, InviteTrackerError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("An Invite Tracker command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    # ---------------------------------------------------------------- members

    @app_commands.command(name="invites", description="Show how many people you, or somebody else, invited")
    @app_commands.describe(member="Whose invites to show")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(3, 30)
    async def invites(self, interaction: discord.Interaction, member: discord.Member | None = None):
        await interaction.response.defer(thinking=True)
        member = member or interaction.user
        now = await self.service.standing(member)
        days = now["stay_days"]
        lines = [f"**{amount(now['invites'], 'invite')}**" + (f", place #{now['rank']}" if now["rank"] else "")]
        if now["bonus"]:
            lines.append(f"-# Includes {now['bonus']:+,} from staff")
        if now["waiting"]:
            stay = f", until they have been here for {amount(days, 'day')}" if days else ""
            lines.append(f"⏳ {now['waiting']:,} still waiting{stay}")
        if now["left"]:
            lines.append(f"📤 {now['left']:,} left the server")
        if now["refused"]:
            lines.append(f"🚫 {now['refused']:,} not counted, for example new accounts or people who were here before")
        if now["next"]:
            needed, role_id = now["next"]
            lines.append(f"\n🎁 {amount(needed - now['invites'], 'more invite')} to get <@&{role_id}>")
        embed = discord.Embed(
            title=f"💌 Invites of {plain(member.display_name)}"[:256], description="\n".join(lines), color=0x4F46E5
        )
        await reply(interaction, embed=embed, ephemeral=False)

    @app_commands.command(name="invite-leaderboard", description="Show who invited the most people")
    @app_commands.describe(page="Which page to show")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(3, 30)
    async def leaderboard(self, interaction: discord.Interaction, page: app_commands.Range[int, 1, 100_000] = 1):
        await interaction.response.defer(thinking=True)
        board = await self.service.leaderboard((page - 1) * PER_PAGE, PER_PAGE)
        pages = max(1, -(-board["total"] // PER_PAGE))
        if page > pages:
            raise InviteTrackerError(f"The leaderboard has only {amount(pages, 'page')}.")
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = []
        for entry in board["members"]:
            place = medals.get(entry["rank"], f"**#{entry['rank']}**")
            waiting = f" · {entry['waiting']:,} waiting" if entry["waiting"] else ""
            lines.append(f"{place} {plain(entry['name'])}\n-# {amount(entry['invites'], 'invite')}{waiting}")
        embed = discord.Embed(
            title="💌 Invite leaderboard", color=0x4F46E5,
            description="\n".join(lines) or "Nobody has invited anyone yet. Make a link and share it!",
        )
        embed.set_footer(text=f"Page {page} of {pages}")
        await reply(interaction, embed=embed, ephemeral=False)

    # ------------------------------------------------------------------ staff

    @admin.command(name="who", description="Show who invited a member, and whether it counts")
    @app_commands.describe(member="The member who was invited")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def who(self, interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        found = await self.service.who_invited(member)
        by = f"was invited by <@{found['inviter']['id']}>" if found["inviter"] else "joined"
        link = f" with the link `{found['code']}`" if found["code"] else ""
        await reply(interaction, f"{member.mention} {by}{link} <t:{found['joined_at']}:R>.\n{found['explanation']}.")

    @admin.command(name="assign", description="Set who invited a member. It counts once the member stayed long enough")
    @app_commands.describe(member="The member who was invited", inviter="Who invited them")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def assign(self, interaction: discord.Interaction, member: discord.Member, inviter: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        found = await self.service.assign(member, inviter)
        await reply(
            interaction, f"✅ {member.mention} was invited by {inviter.mention}.\n{found['explanation']}."
        )

    @admin.command(name="bonus", description="Add invites to a member's number, or take some off")
    @app_commands.describe(member="Whose number to change", number="How many to add. Write -5 to take 5 off")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def bonus(
        self, interaction: discord.Interaction, member: discord.Member,
        number: app_commands.Range[int, -MAX_INVITES, MAX_INVITES],
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        now = await self.service.change_bonus(member, number, add=True)
        await reply(interaction, f"✅ {member.mention} now has {amount(now['invites'], 'invite')}.")

    @rewards.command(name="add", description="Give a role to members who invited enough people")
    @app_commands.describe(invites="How many people they have to invite", role="The role")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def reward_add(
        self, interaction: discord.Interaction, invites: app_commands.Range[int, 1, MAX_INVITES], role: discord.Role
    ):
        user = interaction.user
        if role >= user.top_role and user.id != interaction.guild.owner_id:
            raise InviteTrackerError("You can only add roles below your own highest role.")
        await self.service.set_reward(role, invites)
        problem = self.service.role_problem(interaction.guild, role)
        text = f"✅ Members get {role.mention} for {amount(invites, 'invite')}."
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
        lines = [
            f"**{amount(needed, 'invite')}:** <@&{role_id}>" for role_id, needed in self.service.rewards.items()
        ] or ["There are no role rewards yet."]
        overview = await self.service.overview()
        days = overview["stay_days"]
        lines.append(
            f"An invite counts once the new member has stayed for {amount(days, 'day')}." if days
            else "An invite counts right away."
        )
        lines += [f"⚠️ {problem}" for problem in overview["problems"]]
        text = "\n".join(lines)
        await reply(interaction, text if len(text) <= 2000 else text[:1999] + "…")

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_ready(self):
        self.service.reconnected()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if not member.bot:
            self.service.arrived(member)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.bot:
            return
        try:
            await self.service.departed(member)
        except InviteTrackerError:
            pass  # The plugin is stopping.

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite):
        self.service.link_created(invite)

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite):
        self.service.link_deleted(invite)
