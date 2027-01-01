"""Slash commands and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from .clock import PERIODS
from .errors import StatsBotError
from .figures import MEASURES
from .report import COLOR, TITLES, can_read, channel_lines, member_lines, picture
from .service import StatsService
from .text import amount, change, count, duration, plain

PER_PAGE = 10
Period = app_commands.Choice[int]
Spoken = discord.TextChannel | discord.VoiceChannel | discord.StageChannel | discord.ForumChannel
PERIOD_CHOICES = [app_commands.Choice(name=f"Last {name}", value=days) for days, name in PERIODS.items()]
WHAT = [app_commands.Choice(name="Messages", value="messages"), app_commands.Choice(name="Voice time", value="voice")]


async def reply(interaction: discord.Interaction, content: str | None = None, **options):
    """Answer whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    options.setdefault("ephemeral", True)
    try:
        await send(content, allowed_mentions=discord.AllowedMentions.none(), **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class StatsBotCog(commands.Cog):
    stats = app_commands.Group(name="stats", description="How active the server is", guild_only=True)
    admin = app_commands.Group(
        name="stats-admin", description="Look after StatsBot", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: StatsService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, app_commands.CommandOnCooldown):
            await reply(interaction, f"❌ Try again in {round(original.retry_after) + 1} seconds.")
        elif isinstance(original, StatsBotError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A StatsBot command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    # ------------------------------------------------------------- statistics

    def _audience(self, interaction: discord.Interaction, private: bool):
        """A check whether whoever reads the answer may know about a channel."""
        guild, here = interaction.guild, interaction.channel
        board = guild.get_channel((getattr(here, "parent", None) or here).id)
        if private:
            return lambda channel: channel.permissions_for(interaction.user).view_channel
        if board is None:
            return lambda channel: channel.permissions_for(guild.default_role).view_channel
        return lambda channel: can_read(channel, board)

    async def _begin(self, interaction: discord.Interaction, private: bool = False):
        private = private or not self.service.config.public
        await interaction.response.defer(ephemeral=private, thinking=True)
        return private, self._audience(interaction, private)

    async def _send(self, interaction, private: bool, embed: discord.Embed, series: list[dict]):
        file = await picture(self.service.log, series)
        options = {}
        if file:
            embed.set_image(url="attachment://activity.png")
            options["file"] = file
        await reply(interaction, embed=embed, ephemeral=private, **options)

    @stats.command(name="server", description="Show how active the server is")
    @app_commands.describe(period="How far back to look. Four weeks unless you choose something else")
    @app_commands.choices(period=PERIOD_CHOICES)
    @app_commands.checks.cooldown(3, 30)
    async def server(self, interaction: discord.Interaction, period: Period | None = None):
        days = period.value if period else 28
        private, show = await self._begin(interaction)
        found = await self.service.overview(days)
        totals, before = found["totals"], found["totals"]["before"] or {}

        def compared(text: str, measure: str) -> str:
            difference = change(totals[measure], before.get(measure))
            return f"**{text}**" + (f"\n{difference}" if difference else "")

        embed = discord.Embed(title=f"📈 {plain(interaction.guild.name)}", color=COLOR,
                              description=f"Last {PERIODS[days]}")
        embed.add_field(name="Messages", value=compared(f"{totals['messages']:,}", "messages"))
        embed.add_field(name="Voice time", value=compared(duration(totals["voice"]), "voice"))
        embed.add_field(name="Active members", value=f"**{totals['active']:,}** of {totals['members']:,}")
        for measure in MEASURES:
            rows = await self.service.top_channels(days, measure, show)
            if rows:
                embed.add_field(name=f"Top channels by {TITLES[measure]}", value=channel_lines(rows, measure))
        embed.set_footer(text=self._since(days) or ("Compared with the time before" if before else ""))
        await self._send(interaction, private, embed, found["series"])

    def _since(self, days: int) -> str:
        known = self.service.today() - self.service.first_day + 1
        return f"Counted for {count(known, 'day')} so far" if known < days else ""

    @stats.command(name="member", description="Show how active you are, or somebody else")
    @app_commands.describe(member="Whose numbers to show", period="How far back to look")
    @app_commands.choices(period=PERIOD_CHOICES)
    @app_commands.checks.cooldown(3, 30)
    async def member(
        self, interaction: discord.Interaction, member: discord.Member | None = None, period: Period | None = None
    ):
        days, member = period.value if period else 28, member or interaction.user
        private, show = await self._begin(interaction)
        found = await self.service.member_details(member, days)
        embed = discord.Embed(title=f"📈 {plain(member.display_name)}", color=COLOR,
                              description=f"Last {PERIODS[days]}")
        for measure, name in (("messages", "Messages"), ("voice", "Voice time")):
            rank = found["ranks"][measure]
            value = f"{found[measure]:,}" if measure == "messages" else duration(found[measure])
            embed.add_field(name=name, value=f"**{value}**" + (f"\n#{rank:,} on the server" if rank else ""))
        embed.add_field(name="Active on", value=f"**{count(found['active_days'], 'day')}**")
        for measure in MEASURES:
            rows = await self.service.top_channels(days, measure, show, member.id)
            if rows:
                embed.add_field(name=f"Channels by {TITLES[measure]}", value=channel_lines(rows, measure))
        embed.set_footer(text=self._since(days))
        await self._send(interaction, private, embed, found["series"])

    @stats.command(name="channel", description="Show how active a channel is")
    @app_commands.describe(channel="Which channel", period="How far back to look")
    @app_commands.choices(period=PERIOD_CHOICES)
    @app_commands.checks.cooldown(3, 30)
    async def channel(self, interaction: discord.Interaction, channel: Spoken, period: Period | None = None):
        if not channel.permissions_for(interaction.user).view_channel:
            raise StatsBotError("You cannot see that channel.")
        days = period.value if period else 28
        # A channel that others here cannot see is only shown to whoever asked.
        private, _ = await self._begin(interaction, not self._audience(interaction, False)(channel))
        found = await self.service.channel_details(channel, days)
        embed = discord.Embed(title="📈 Channel activity", color=COLOR,
                              description=f"<#{channel.id}>, last {PERIODS[days]}")
        embed.add_field(name="Messages", value=f"**{found['messages']:,}**")
        embed.add_field(name="Voice time", value=f"**{duration(found['voice'])}**")
        embed.add_field(name="Members", value=f"**{found['people']:,}**")
        for measure in MEASURES:
            if found["members"][measure]:
                embed.add_field(name=f"Top members by {TITLES[measure]}",
                                value=member_lines(found["members"][measure], measure))
        embed.set_footer(text=self._since(days))
        await self._send(interaction, private, embed, found["series"])

    @stats.command(name="top", description="Show the most active members or channels")
    @app_commands.describe(of="Members or channels", by="What to compare", period="How far back to look",
                           page="Which page to show")
    @app_commands.choices(
        of=[app_commands.Choice(name=name, value=name.lower()) for name in ("Members", "Channels")],
        by=WHAT, period=PERIOD_CHOICES)
    @app_commands.checks.cooldown(3, 30)
    async def top(
        self, interaction: discord.Interaction, of: app_commands.Choice[str],
        by: app_commands.Choice[str] | None = None, period: Period | None = None,
        page: app_commands.Range[int, 1, 10_000] = 1,
    ):
        days, measure = period.value if period else 28, by.value if by else "messages"
        private, show = await self._begin(interaction)
        if of.value == "members":
            rows = [(plain(row["name"]), row[measure]) for row in await self.service.members(days, measure)]
        else:
            rows = [
                (f"<#{row['id']}>", row[measure]) for row in await self.service.channels(days, measure)
                if row["id"] and row[measure] and show(interaction.guild.get_channel(int(row["id"])))
            ]
        pages = max(1, -(-len(rows) // PER_PAGE))
        page = min(page, pages)
        start = (page - 1) * PER_PAGE
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = [f"{medals.get(place, f'**#{place}**')} {name} · {amount(measure, value)}"
                 for place, (name, value) in enumerate(rows[start:start + PER_PAGE], start + 1)]
        embed = discord.Embed(
            title=f"📈 Top {of.value} by {TITLES[measure]}", color=COLOR,
            description=f"Last {PERIODS[days]}\n\n" + ("\n".join(lines) or "Nothing was counted yet."))
        embed.set_footer(text=" · ".join(filter(None, (f"Page {page} of {pages}", self._since(days)))))
        await reply(interaction, embed=embed, ephemeral=private)

    @stats.command(name="privacy", description="Decide whether StatsBot may keep statistics about you")
    @app_commands.describe(choice="What you want")
    @app_commands.choices(choice=[
        app_commands.Choice(name="Do not keep statistics about me", value="hide"),
        app_commands.Choice(name="Keep statistics about me", value="show"),
    ])
    @app_commands.checks.cooldown(3, 60)
    async def privacy(self, interaction: discord.Interaction, choice: app_commands.Choice[str]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if choice.value == "hide":
            new = await self.service.hide(interaction.user)
            text = ("✅ Your name was taken off all statistics. What you do still counts for the server and its "
                    "channels, but without saying that it was you. You get no activity roles."
                    if new else "✅ There are no statistics about you already.")
        else:
            new = await self.service.unhide(interaction.user)
            text = "✅ You are counted from now on." if new else "✅ You are counted already."
        await reply(interaction, text)

    # ------------------------------------------------------------------ staff

    @admin.command(name="status", description="Show what StatsBot does, and anything that is in the way")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = self.service.require_guild()
        await self.service.refresh()
        config = self.service.config
        report = f"{config.report.title()}, in <#{config.report_channel_id}>" if config.report != "off" else "None"
        lines = [
            f"**Counted for:** {count(self.service.today() - self.service.started + 1, 'day')}",
            f"**Time zone:** {config.zone}",
            f"**Report:** {report}",
            f"**Activity roles:** {' '.join(f'<@&{role_id}>' for role_id in self.service.roles.rules) or 'None'}",
            *(f"⚠️ {problem}" for problem in self.service.problems(guild)),
        ]
        text = "\n".join(lines)
        await reply(interaction, text if len(text) <= 2000 else text[:1999] + "…")

    @admin.command(name="quiet", description="Show members who did nothing for a while")
    @app_commands.describe(days="For how many days")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def quiet(self, interaction: discord.Interaction, days: app_commands.Range[int, 1, 90] = 30):
        await interaction.response.defer(ephemeral=True, thinking=True)
        found = await self.service.quiet(days)
        if found["missing_days"]:
            raise StatsBotError(f"StatsBot has not counted for long enough. Ask again in "
                                f"{count(found['missing_days'], 'day')}, or choose fewer days.")
        people = found["members"]
        lines = [f"- {plain(row['name'])}, {'last active on ' + row['last'] if row['last'] else 'never active so far'}"
                 for row in people[:20]]
        if len(people) > 20:
            lines.append(f"And {len(people) - 20:,} more, on the dashboard page.")
        head = f"**{count(len(people), 'member')}** wrote nothing and {'was' if len(people) == 1 else 'were'} not in " \
               f"voice in the last {count(days, 'day')}."
        await reply(interaction, "\n".join([head, *lines])[:2000])

    @admin.command(name="report", description="Post the report about the last week or month now")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def report(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        name = await self.service.post_report()
        await reply(interaction, f"✅ The report is posted in #{plain(name)}.")

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        person = message.author
        if message.guild is None or person.bot or message.webhook_id or not hasattr(person, "roles"):
            return
        if message.type in (discord.MessageType.default, discord.MessageType.reply):
            self.service.count_message(message)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if not member.bot:
            await self._handle(self.service.came(member))

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if not member.bot:
            await self._handle(self.service.went(member))

    async def _handle(self, work):
        try:
            await work
        except StatsBotError:
            pass  # The plugin is stopping.
