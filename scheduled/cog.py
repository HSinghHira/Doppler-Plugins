"""Slash commands."""

from datetime import datetime, timedelta

import discord
from discord import app_commands
from discord.ext import commands

from .errors import ScheduleError
from .service import ScheduleService
from .timing import ONCE

REPEATS = [
    app_commands.Choice(name=name, value=value) for name, value in (
        ("Only once", ONCE), ("Every hour", "hours"), ("Every day", "days"), ("Every week", "weeks"),
        ("Every month", "months"), ("Every year", "years"),
    )
]
STATUS = {"on": "🟢", "paused": "⏸️", "finished": "✅"}


async def reply(interaction: discord.Interaction, content: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def plain(text: str) -> str:
    return discord.utils.escape_markdown(text, ignore_links=False)


def at(moment: int) -> str:
    """Discord shows it in the reader's own time zone."""
    return f"<t:{moment}:F> (<t:{moment}:R>)"


async def begin(interaction: discord.Interaction):
    """Check who asks, and give Discord time."""
    if not interaction.user.guild_permissions.manage_guild:
        raise ScheduleError("You need the Manage Server permission to do that.", 403)
    await interaction.response.defer(ephemeral=True, thinking=True)


class ScheduleCog(commands.Cog):
    schedule = app_commands.Group(
        name="schedule", description="Messages that are posted at a time you choose", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: ScheduleService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, ScheduleError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A Scheduled Messages command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    async def _names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        if not interaction.user.guild_permissions.manage_guild:
            return []
        try:
            messages = await self.service.busy(self.service.store.all())
        except ScheduleError:
            return []   # The plugin is stopping.
        return [app_commands.Choice(name=message["spec"]["name"], value=str(message["id"])) for message in messages
                if current.casefold() in message["spec"]["name"].casefold()][:25]

    @staticmethod
    def _id(message: str) -> int:
        if not message.isascii() or not message.isdigit() or len(message) > 15:
            raise ScheduleError("Choose one of the suggested messages.")
        return int(message)

    @schedule.command(name="add", description="Plan a message. The dashboard page offers more choices")
    @app_commands.describe(
        channel="Where to post it", text="The message. Write \\n for a new line", time="Such as 18:00",
        date="The first day, such as 2027-12-31. Otherwise the next time the clock shows that time",
        repeat="How often. Weekly, monthly and yearly messages keep the day of the first one",
        notify="A role to mention",
    )
    @app_commands.choices(repeat=REPEATS)
    async def add(self, interaction: discord.Interaction, channel: discord.TextChannel, text: str, time: str,
                  date: str | None = None, repeat: str = ONCE, notify: discord.Role | None = None):
        await begin(interaction)
        # The bot may be allowed more than whoever asks it.
        permissions = channel.permissions_for(interaction.user)
        if not (permissions.view_channel and permissions.send_messages):
            raise ScheduleError(f"You cannot write in #{channel.name} yourself.", 403)
        mention = "none"
        if notify is not None:
            if not notify.mentionable and not permissions.mention_everyone:
                raise ScheduleError(f"You cannot mention {notify.name} yourself.", 403)
            mention = "everyone" if notify.is_default() else str(notify.id)
        time = time.strip().zfill(5)
        saved = await self.service.busy(self.service.save(None, {
            "channel_id": str(channel.id), "mention": mention, "text": text.replace("\\n", "\n"),
            "schedule": {"start": date.strip() if date else await self._next_day(time), "time": time,
                         "repeat": repeat},
        }))
        await reply(interaction, f"✅ **{plain(saved['name'])}** is posted in #{channel.name} "
                                 f"on {at(saved['next_at'])}.")

    async def _next_day(self, time: str) -> str:
        now = datetime.now(await self.service.zone())
        # Both look like 18:00, so they can be compared as text.
        return (now.date() + timedelta(days=time <= now.strftime("%H:%M"))).isoformat()

    @schedule.command(name="list", description="Show all planned messages")
    async def show(self, interaction: discord.Interaction):
        await begin(interaction)
        overview = await self.service.busy(self.service.overview())
        messages = sorted(overview["messages"], key=lambda message: message["next_at"] or float("inf"))
        lines = []
        for message in messages:
            line = f"{STATUS[message['status']]} **{plain(message['spec']['name'])}** in " \
                   f"{'#' + message['channel'] if message['channel'] else 'a deleted channel'}\n-# {message['summary']}"
            if message["next_at"]:
                line += f" · next <t:{message['next_at']}:R>"
            if message["problem"]:
                line += f"\n-# ⚠️ {plain(message['problem'])}"
            lines.append(line)
        if not lines:
            lines = ["Nothing is planned yet. Use `/schedule add` or the dashboard page."]
        if overview["zone"] is None:
            lines.insert(0, "⚠️ The time zone in the settings does not exist, so nothing is posted.")
        text, left = "", len(lines)
        for line in lines:
            if len(text) + len(line) > 1900:
                text += f"\n… and {left} more on the dashboard page."
                break
            text, left = f"{text}\n{line}", left - 1
        await reply(interaction, text.strip())

    @schedule.command(name="post", description="Post a copy now, without notifying anybody")
    @app_commands.describe(message="Which one")
    @app_commands.autocomplete(message=_names)
    async def post(self, interaction: discord.Interaction, message: str):
        await begin(interaction)
        await reply(interaction, f"✅ Posted in #{await self.service.busy(self.service.post(self._id(message)))}.")

    @schedule.command(name="skip", description="Leave out the next post of a repeating message")
    @app_commands.describe(message="Which one")
    @app_commands.autocomplete(message=_names)
    async def skip(self, interaction: discord.Interaction, message: str):
        await begin(interaction)
        result = await self.service.busy(self.service.skip(self._id(message)))
        await reply(interaction, f"✅ Skipped. **{plain(result['name'])}** is posted next on {at(result['next_at'])}.")

    @schedule.command(name="pause", description="Stop posting a message until you resume it")
    @app_commands.describe(message="Which one")
    @app_commands.autocomplete(message=_names)
    async def pause(self, interaction: discord.Interaction, message: str):
        await begin(interaction)
        result = await self.service.busy(self.service.turn(self._id(message), False))
        await reply(interaction, f"✅ **{plain(result['name'])}** is paused.")

    @schedule.command(name="resume", description="Continue a paused message")
    @app_commands.describe(message="Which one")
    @app_commands.autocomplete(message=_names)
    async def resume(self, interaction: discord.Interaction, message: str):
        await begin(interaction)
        result = await self.service.busy(self.service.turn(self._id(message), True))
        await reply(interaction, f"✅ **{plain(result['name'])}** is posted next on {at(result['next_at'])}.")

    @schedule.command(name="delete", description="Delete a planned message. What was posted stays")
    @app_commands.describe(message="Which one")
    @app_commands.autocomplete(message=_names)
    async def delete(self, interaction: discord.Interaction, message: str):
        await begin(interaction)
        result = await self.service.busy(self.service.delete(self._id(message)))
        await reply(interaction, f"✅ Deleted **{plain(result)}**.")
