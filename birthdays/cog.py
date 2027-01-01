"""Slash commands."""

from datetime import UTC

import discord
from discord import app_commands
from discord.ext import commands

from .calendar import MONTHS, moment, written
from .errors import BirthdayError
from .messages import plain
from .service import BirthdayService

MONTH_CHOICES = [app_commands.Choice(name=name, value=number) for number, name in enumerate(MONTHS, start=1)]
UPCOMING = 10


async def reply(interaction: discord.Interaction, content: str | None = None, **options):
    """Answer whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    options.setdefault("ephemeral", True)
    try:
        await send(content, allowed_mentions=discord.AllowedMentions.none(), **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class BirthdaysCog(commands.Cog):
    birthday = app_commands.Group(name="birthday", description="Birthdays on this server", guild_only=True)
    staff = app_commands.Group(
        name="birthday-admin", description="Manage birthdays", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: BirthdayService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, BirthdayError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A Birthdays command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    # ---------------------------------------------------------------- members

    @birthday.command(name="set", description="Tell the server when your birthday is")
    @app_commands.describe(day="The day of the month", month="The month",
                           year="Optional. With it, others may see how old you turn.")
    @app_commands.choices(month=MONTH_CHOICES)
    async def set(self, interaction: discord.Interaction, day: app_commands.Range[int, 1, 31], month: int,
                  year: app_commands.Range[int, 1900, 2100] | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        saved = await self.service.busy(self.service.set(interaction.user, day, month, year))
        lines = [f"✅ Your birthday is saved as **{saved['date']}**."]
        if saved["today"]:
            lines.append("That is today. Happy birthday! 🎉")
        elif saved["late"]:
            lines.append(f"You were celebrated not long ago, so the next time is in {saved['on'].year}.")
        if not saved["eligible"]:
            lines.append("You will be celebrated once you are a full member of this server.")
        elif saved["paused"]:
            lines.append("Birthdays are not celebrated here yet. Staff still have to finish the setup.")
        if year and saved["ages"]:
            lines.append("Others can see how old you turn. To change that, enter your birthday without the year.")
        lines.append("-# `/birthday remove` deletes it.")
        await reply(interaction, "\n".join(lines))

    @birthday.command(name="remove", description="Delete your birthday")
    async def remove(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.busy(self.service.remove(interaction.user.id))
        await reply(interaction, "✅ Your birthday is deleted.")

    @birthday.command(name="show", description="Show when somebody has their birthday")
    @app_commands.describe(member="Whose birthday to show. Leave it out for your own.")
    async def show(self, interaction: discord.Interaction, member: discord.Member | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        who = member or interaction.user
        mine = who.id == interaction.user.id
        entry, config = await self.service.busy(self.service.show(who)), await self.service.config()
        if entry is None:
            raise BirthdayError("You have not entered your birthday. Use /birthday set." if mine
                                else "That member has not entered a birthday.")
        birthday = entry.birthday
        # The year is for the owner only, unless ages are shown anyway.
        date = written(birthday.day, birthday.month, birthday.year if mine else None)
        turns = f" and turn{'' if mine else 's'} {entry.turns}" if entry.turns and (mine or config.ages) else ""
        owner = "You have your" if mine else f"**{plain(who.display_name)}** has their"
        await reply(interaction, f"🎂 {owner} birthday on **{date}**{turns}{' in ' if turns else ', next in '}"
                                 f"{entry.on.year}.")

    @birthday.command(name="next", description="Show whose birthdays come next")
    async def next(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False, thinking=True)
        entries, config, today = await self.service.busy(self.service.upcoming(UPCOMING))
        lines = []
        for entry in entries:
            age = f" (turns {entry.turns})" if entry.turns and config.ages else ""
            when = "today 🎉" if entry.on == today else \
                f"<t:{int(moment(entry.on, 12, config.where or UTC))}:R>"
            name = plain(entry.member.display_name)
            lines.append(f"**{written(entry.on.day, entry.on.month)}** · {name}{age} · {when}")
        embed = discord.Embed(title="🎂 Next birthdays", color=0x4F46E5,
                              description="\n".join(lines) or "Nobody has entered a birthday yet.")
        embed.set_footer(text="Add yours with /birthday set")
        await reply(interaction, embed=embed, ephemeral=False)

    # ------------------------------------------------------------------ staff

    @staff.command(name="set", description="Enter or correct a member's birthday")
    @app_commands.describe(member="Whose birthday it is", day="The day of the month", month="The month",
                           year="Optional. With it, others may see how old they turn.")
    @app_commands.choices(month=MONTH_CHOICES)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def staff_set(self, interaction: discord.Interaction, member: discord.Member,
                        day: app_commands.Range[int, 1, 31], month: int,
                        year: app_commands.Range[int, 1900, 2100] | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        saved = await self.service.busy(self.service.set(member, day, month, year, staff=True))
        await reply(interaction, f"✅ The birthday of {plain(member.display_name)} is saved as **{saved['date']}**.")

    @staff.command(name="remove", description="Delete a member's birthday")
    @app_commands.describe(member="Whose birthday to delete")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def staff_remove(self, interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.busy(self.service.remove(member.id))
        await reply(interaction, f"✅ The birthday of {plain(member.display_name)} is deleted.")

    @staff.command(name="test", description="Post the birthday message as if it were the bot's birthday")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def test(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, f"✅ Posted in #{await self.service.busy(self.service.test())}. Nobody was notified.")

    @staff.command(name="status", description="Show whether birthdays work, and what is missing")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        overview = await self.service.busy(self.service.overview())
        if not overview["connected"]:
            raise BirthdayError("The bot is still connecting to Discord. Try again in a moment.", 503)
        lines = [
            f"🎂 Birthdays saved: **{overview['saved']}**, today: **{len(overview['celebrating'])}**",
            "Message: " + (f"#{overview['channel']} at {overview['time']} ({overview['zone']})"
                            if overview["channel"] else "off"),
            "Role for the day: " + (f"@{plain(overview['role'])}" if overview["role"] else "off"),
            *(f"⚠️ {problem}" for problem in overview["problems"]),
        ]
        await reply(interaction, "\n".join(lines)[:2000])
