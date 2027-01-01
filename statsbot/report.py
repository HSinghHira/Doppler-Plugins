"""The report about the last week or month, and the looks of everything posted in Discord."""

import asyncio
import io
from datetime import date

import discord

from . import chart
from .clock import DAYS, report_due, report_period
from .errors import StatsBotError
from .figures import MEASURES
from .text import amount, change, duration, plain

COLOR = 0x4F46E5
NOTE = "report"
TITLES = {"messages": "messages", "voice": "voice time"}


def can_read(channel, board) -> bool:
    """Whether everybody who sees `board` may know about `channel`."""
    people = [role for role in board.guild.roles if not role.is_bot_managed()]
    people += [who for who in board.overwrites if isinstance(who, discord.Member) and not who.bot]
    return all(
        channel.permissions_for(who).view_channel for who in people if board.permissions_for(who).view_channel)


def channel_lines(rows: list[dict], measure: str) -> str:
    return "\n".join(f"<#{row['id']}> · {amount(measure, row['value'])}" for row in rows) or "Nothing yet"


def member_lines(rows: list[dict], measure: str) -> str:
    return "\n".join(
        f"**{place}.** {plain(row['name'])} · {amount(measure, row['value'])}" for place, row in enumerate(rows, 1)
    ) or "Nothing yet"


async def picture(log, series: list[dict]) -> discord.File | None:
    """The chart, unless there is nothing to draw."""
    if not any(bar["messages"] or bar["voice"] for bar in series):
        return None
    try:
        data = await asyncio.to_thread(chart.render, series)
    except Exception:
        # The numbers matter more than the picture.
        log.exception("The chart could not be drawn. Only text is posted.")
        return None
    return discord.File(io.BytesIO(data), "activity.png", description="Messages and voice time over the period")


class Reports:
    def __init__(self, service):
        self.service, self.store, self.log = service, service.store, service.log
        self.failure: str | None = None     # Why the last one is missing, for the page.

    def _channel(self, guild) -> discord.TextChannel:
        channel_id = self.service.config.report_channel_id
        channel = guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            raise StatsBotError("Choose a text channel for the report in the settings.")
        permissions = channel.permissions_for(guild.me)
        needed = (("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("embed_links", "Embed Links"),
                  ("attach_files", "Attach Files"))
        if missing := [name for key, name in needed if not getattr(permissions, key)]:
            raise StatsBotError(f"The report cannot be posted in #{channel.name}: missing {', '.join(missing)}.")
        return channel

    def problems(self, guild) -> list[str]:
        try:
            self._channel(guild)
        except StatsBotError as error:
            return [error.message]
        return [self.failure] if self.failure else []

    async def post_when_due(self, guild):
        config = self.service.config
        before = await self.store.note(NOTE)
        if config.report == "off":
            self.failure = None
            if before is not None:
                await self.store.set_note(NOTE, None)
            return
        due = report_due(config.report, config.report_hour, self.service.now())
        mode, _, day = (before or "").partition(":")
        if mode == config.report and date.fromisoformat(day) >= due:
            return
        # Written down first, so that a mistake cannot post it every minute.
        await self.store.set_note(NOTE, f"{config.report}:{due.isoformat()}")
        if mode != config.report:
            return      # Just turned on. The first one comes when a whole period is over.
        try:
            await self.post(guild)
        except StatsBotError as error:
            self.failure = error.message
            self.log.warning("The report was not posted: %s", error.message)

    async def post(self, guild) -> str:
        config = self.service.config
        if config.report == "off":
            raise StatsBotError("Choose a weekly or monthly report in the settings first.")
        channel = self._channel(guild)
        due = report_due(config.report, config.report_hour, self.service.now())
        first, last = report_period(config.report, due)
        if last < self.service.first_day:
            raise StatsBotError("There are no numbers of that time yet. The first report comes after the next full "
                                f"{'week' if config.report == 'weekly' else 'month'}.")
        await self.service.flush()
        embed, file = await self._compose(guild, channel, first, last)
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none(),
                               **({"file": file} if file else {}))
        except discord.HTTPException as error:
            raise StatsBotError(f"Discord did not accept the report in #{channel.name} (error {error.status}, "
                                f"code {error.code}).", 502) from error
        self.failure = None
        return channel.name

    async def _compose(self, guild, channel, first: int, last: int):
        figures, weekly = self.service.figures, self.service.config.report == "weekly"
        totals = await figures.summary(guild, first, last)
        before = totals["before"] or {}
        begin, end = date.fromordinal(first), date.fromordinal(last)
        when = f"{begin.day} {begin:%B} to {end.day} {end:%B %Y}" if weekly else f"{begin:%B %Y}"
        embed = discord.Embed(title=f"📈 {'The week' if weekly else 'The month'} on {plain(guild.name)}",
                              description=when, color=COLOR)

        def compared(text: str, measure: str) -> str:
            difference = change(totals[measure], before.get(measure))
            return f"**{text}**" + (f"\n{difference}" if difference else "")

        embed.add_field(name="Messages", value=compared(f"{totals['messages']:,}", "messages"))
        embed.add_field(name="Voice time", value=compared(duration(totals["voice"]), "voice"))
        embed.add_field(name="Active members", value=f"**{totals['active']:,}**")
        for measure in MEASURES:
            rows = await figures.top_channels(guild, first, last, measure, show=lambda c: can_read(c, channel))
            if rows:
                embed.add_field(name=f"Top channels by {TITLES[measure]}", value=channel_lines(rows, measure),
                                inline=False)
        if self.service.config.report_members:
            for measure in MEASURES:
                if rows := await figures.top_members(guild, first, last, measure):
                    embed.add_field(name=f"Top members by {TITLES[measure]}", value=member_lines(rows, measure),
                                    inline=False)
        busiest = await figures.busiest(first, last)
        if busiest:
            embed.add_field(name="Busiest hour", value=f"{DAYS[busiest[0]]}, {busiest[1]}:00")
        embed.add_field(name="Joined and left", value=f"{totals['joins']:,} joined, {totals['leaves']:,} left")
        foot = ["Compared with the time before"] if before.get("messages") or before.get("voice") else []
        if self.service.first_day > first:
            foot.append(f"Counted since {date.fromordinal(self.service.first_day):%d %B}")
        if foot:
            embed.set_footer(text=" · ".join(foot))
        series = figures.series(first, last, 1, await self.store.by_day(first, last))
        file = await picture(self.log, series)
        if file:
            embed.set_image(url="attachment://activity.png")
        return embed, file
