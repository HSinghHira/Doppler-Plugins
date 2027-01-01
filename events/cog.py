"""Slash commands, and the buttons below the events."""

import time

import discord
from discord import app_commands
from discord.ext import commands

from .errors import EventError
from .messages import ENTER, LEAVE, NO_MENTIONS, full
from .service import EventService
from .spec import MAX_PLACE, MAX_PLACES, MAX_TEXT, MAX_TITLE
from .store import OPEN
from .when import REPEATS, parse_length, parse_start

REMINDERS = [1440, 60]      # For events from a command, in minutes before the start.


async def reply(interaction: discord.Interaction, content: str, **options):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=NO_MENTIONS, **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def plain(text: str) -> str:
    return discord.utils.escape_markdown(text, ignore_links=False)


def is_staff(member) -> bool:
    permissions = member.guild_permissions
    return permissions.administrator or permissions.manage_events or permissions.manage_guild


async def begin(interaction: discord.Interaction):
    """Check who asks, and give Discord time."""
    if not is_staff(interaction.user):
        raise EventError("You need the Manage Events permission to do that.", 403)
    await interaction.response.defer(ephemeral=True, thinking=True)


def _id(event: str) -> int:
    if not event.isascii() or not event.isdigit() or len(event) > 15:
        raise EventError("Choose one of the suggested events.")
    return int(event)


class EventCog(commands.Cog):
    event = app_commands.Group(
        name="event", description="Events that members sign up for with a button", guild_only=True,
        default_permissions=discord.Permissions(manage_events=True),
    )

    def __init__(self, service: EventService):
        self.service = service

    async def _report(self, interaction: discord.Interaction, error: Exception):
        if isinstance(error, EventError):
            await reply(interaction, f"❌ {error.message}")
        else:
            self.service.log.error("An event action failed.", exc_info=error)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await self._report(interaction, getattr(error, "original", error))

    async def _running(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        if not is_staff(interaction.user):
            return []
        try:
            events = await self.service.busy(self.service.store.all())
        except EventError:
            return []   # The plugin is stopping.
        return [
            app_commands.Choice(name=found["spec"]["title"][:100], value=str(found["id"]))
            for found in sorted(events, key=lambda found: found["starts_at"])
            if found["status"] == OPEN and current.casefold() in found["spec"]["title"].casefold()
        ][:25]

    # --------------------------------------------------------------- commands

    @app_commands.command(name="events", description="Show the coming events and which ones you signed up for")
    @app_commands.guild_only()
    async def events(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        events = await self.service.busy(self.service.upcoming(interaction.user))
        text, left = "", len(events)
        for found in events:
            spec, starts_at = found["spec"], found["starts_at"]
            when = f"started <t:{starts_at}:R>" if starts_at <= time.time() else f"<t:{starts_at}:F>, <t:{starts_at}:R>"
            places = f"{found['going']:,}" + (f" of {spec['places']:,}" if spec["places"] else "") + " going"
            own = {"going": " · ✅ You are signed up", "waiting": " · 🪑 You are on the waiting list"}.get(
                found["own"], " · full" if full(spec, found["going"]) else "")
            line = f"📅 **{plain(spec['title'])}**\n{when}\n-# {places}{own} · [Open]({found['link']})\n"
            if len(text) + len(line) > 1900:
                text += f"… and {left} more."
                break
            text, left = f"{text}{line}", left - 1
        await reply(interaction, text or "There are no events at the moment.")

    @event.command(name="create", description="Create an event. The dashboard page offers more choices")
    @app_commands.describe(
        title="What it is about", start="Such as 2027-01-31 20:00, friday 20:00, tomorrow 20:00 or in 3h",
        length="How long it lasts, such as 90m or 2h. Otherwise 2 hours",
        places="How many members can sign up. Otherwise everybody", text="More about it. Write \\n for a new line",
        voice="The voice channel where it takes place", place="Where else it takes place",
        channel="Where to post it. Otherwise this channel", role="The role that members need to sign up",
        notify="A role to mention", repeat="Whether the next one is posted when this one is over",
    )
    @app_commands.choices(repeat=[app_commands.Choice(name=name, value=days) for days, name in REPEATS.items()])
    async def create(
        self, interaction: discord.Interaction, title: app_commands.Range[str, 1, MAX_TITLE], start: str,
        length: str = "2h", places: app_commands.Range[int, 1, MAX_PLACES] | None = None,
        text: app_commands.Range[str, 1, MAX_TEXT] | None = None,
        voice: discord.VoiceChannel | discord.StageChannel | None = None,
        place: app_commands.Range[str, 1, MAX_PLACE] | None = None, channel: discord.TextChannel | None = None,
        role: discord.Role | None = None, notify: discord.Role | None = None, repeat: int = 0,
    ):
        await begin(interaction)
        channel = channel or interaction.channel
        # The bot may be allowed more than whoever asks it.
        permissions = channel.permissions_for(interaction.user)
        if not (permissions.view_channel and permissions.send_messages):
            raise EventError(f"You cannot write in #{channel.name} yourself.", 403)
        mention = "none"
        if notify is not None:
            if not notify.mentionable and not permissions.mention_everyone:
                raise EventError(f"You cannot mention {notify.name} yourself.", 403)
            mention = "everyone" if notify.is_default() else str(notify.id)
        starts_at = parse_start(start, (await self.service.busy(self.service.config())).where, time.time())
        created = await self.service.busy(self.service.create({
            "title": title, "text": (text or "").replace("\\n", "\n"), "channel_id": str(channel.id),
            "mention": mention, "length": parse_length(length) // 60, "places": places or 0,
            "voice_id": str(voice.id) if voice else "", "place": place or "", "repeat": repeat,
            "roles": [str(role.id)] if role else [], "reminders": REMINDERS,
        }, starts_at, interaction.user.id))
        await reply(interaction, f"✅ **{plain(created['title'])}** is posted in <#{channel.id}>. "
                                 f"It starts <t:{starts_at}:F>.")

    @event.command(name="cancel", description="Call off an event and tell everybody who signed up")
    @app_commands.describe(event="Which one", skip="For one that repeats: only leave out this time")
    @app_commands.autocomplete(event=_running)
    async def cancel(self, interaction: discord.Interaction, event: str, skip: bool = False):
        await begin(interaction)
        cancelled = await self.service.busy(self.service.cancel(_id(event), skip=skip))
        await reply(interaction, f"✅ **{plain(cancelled['title'])}** is cancelled."
                                 + (" The next one is posted in a moment." if skip else ""))

    @event.command(name="remove", description="Take a member off the list. The next one on the waiting list moves up")
    @app_commands.describe(event="Which one", member="Who cannot take part")
    @app_commands.autocomplete(event=_running)
    async def remove(self, interaction: discord.Interaction, event: str, member: discord.User):
        await begin(interaction)
        title = await self.service.busy(self.service.remove(member.id, _id(event)))
        await reply(interaction, f"✅ <@{member.id}> is off the list of **{plain(title)}**.")

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type is not discord.InteractionType.component:
            return
        custom_id = interaction.data.get("custom_id", "")
        if not custom_id.startswith((ENTER, LEAVE)):
            return
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            event_id = int(custom_id.rpartition(":")[2])
            if custom_id.startswith(ENTER):
                text = await self.service.busy(self.service.enter(interaction.user, event_id))
            else:
                text = await self.service.busy(self.service.leave(interaction.user.id, event_id))
            await reply(interaction, text)
        except Exception as error:
            await self._report(interaction, error)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        await self._note(self.service.member_left(member.id))

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self._note(self.service.messages_deleted(payload.channel_id, {payload.message_id}))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self._note(self.service.messages_deleted(payload.channel_id, payload.message_ids))

    async def _note(self, work):
        try:
            await self.service.busy(work)
        except EventError:
            pass   # The plugin is stopping. It notices after the next start.
