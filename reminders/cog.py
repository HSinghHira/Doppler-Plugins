"""Slash commands, the entry in a message's menu and the buttons under a reminder."""

import functools
import time
from datetime import datetime
from zoneinfo import available_timezones

import discord
from discord import app_commands
from discord.ext import commands

from .errors import ReminderError
from .messages import MAX_TEXT, PREFIX, SNOOZES, buttons, card, one_line, plain
from .service import ReminderService
from .store import due
from .when import REPEATS, parse, spoken, zone

MENU = "Remind me about this"
SUGGESTED = ("in 10 minutes", "in 1 hour", "in 3 hours", "tonight", "tomorrow 9:00", "monday 9:00", "in 1 week")
SERVER = "server"        # Instead of a time zone: the one in the settings.
ONCE = "once"
CHOICES = [app_commands.Choice(name=name, value=value or ONCE) for value, name in REPEATS.items()]
PLACES = [app_commands.Choice(name="In a direct message", value="direct"),
          app_commands.Choice(name="In this channel, where others see it", value="here")]


async def reply(interaction: discord.Interaction, content: str | None, **options):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(), **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def explain(interaction: discord.Interaction, error: Exception, log):
    original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
    if isinstance(original, ReminderError):
        await reply(interaction, f"❌ {original.message}")
    else:
        log.error("A Reminders action failed.", exc_info=original)
        await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")


def at(moment: int) -> str:
    """Discord shows it in the reader's own time zone."""
    return f"<t:{moment}:F> (<t:{moment}:R>)"


def place(reminder: dict) -> str:
    return f"in <#{reminder['channel_id']}>" if reminder["channel_id"] else "in a direct message"


def confirmation(reminder: dict) -> str:
    often = f"\n-# {REPEATS[reminder['repeat']]}" if reminder["repeat"] else ""
    text = f"✅ I will remind you {place(reminder)} on {at(due(reminder))}.{often}"
    if reminder["guessed"]:
        text += (f"\n-# I read that time in the time zone {reminder['guessed']}. If that is not yours, choose it with "
                 "`/reminders timezone`, then use `/reminders change`.")
    return text


@functools.cache
def zones() -> tuple[str, ...]:
    return tuple(sorted(name for name in available_timezones() if "/" in name and not name.startswith(
        ("Etc/", "posix/", "right/", "SystemV/"))) + ["UTC"])


class MessageForm(discord.ui.Modal):
    """When to be reminded of a message that somebody wrote."""

    def __init__(self, service: ReminderService, message: discord.Message):
        super().__init__(title=MENU, timeout=900)
        self.service, self.link = service, message.jump_url
        service.forms.add(self)
        self.when = discord.ui.TextInput(default="tomorrow 9:00", max_length=100)
        self.note = discord.ui.TextInput(style=discord.TextStyle.paragraph, required=False, max_length=MAX_TEXT,
                                         default=one_line(message.clean_content, 300) or None)
        self.add_item(discord.ui.Label(text="When", component=self.when,
                                       description="Such as 20m, in 2 hours, tomorrow 9:00 or friday 18:00"))
        self.add_item(discord.ui.Label(text="What (optional)", component=self.note,
                                       description="You also get a link to the message."))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        reminder = await self.service.busy(self.service.create(
            interaction.user, self.when.value, self.note.value, link=self.link))
        await reply(interaction, confirmation(reminder))

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await explain(interaction, error, self.service.log)


class RemindersCog(commands.Cog):
    reminders = app_commands.Group(name="reminders", description="Your own reminders", guild_only=True)

    def __init__(self, service: ReminderService):
        self.service = service
        self.menu = app_commands.ContextMenu(name=MENU, callback=self.from_message)
        self.menu.guild_only = True
        self.menu.error(self.cog_app_command_error)

    # A cog does not look after entries in the menu of messages by itself.
    async def cog_load(self):
        self.service.bot.tree.add_command(self.menu)

    async def cog_unload(self):
        self.withdraw()

    def withdraw(self):
        """Remove what is registered, also when the rest could not be because another plugin has the name."""
        tree = self.service.bot.tree
        for command in (self.menu, *self.__cog_app_commands__):
            kind = getattr(command, "type", discord.AppCommandType.chat_input)
            if tree.get_command(command.name, type=kind) is command:
                tree.remove_command(command.name, type=kind)
        self.service.bot.remove_listener(self.on_interaction)

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await explain(interaction, error, self.service.log)

    # ------------------------------------------------------------ suggestions

    async def _whens(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        """What the bot understands while somebody types."""
        try:
            where, _ = await self.service.busy(self.service.zone_of(interaction.user.id))
        except ReminderError:
            return []   # The plugin is stopping.
        found, now = [], time.time()
        for text in [current.strip()] if current.strip() else SUGGESTED:
            try:
                moment, _ = parse(text, where, now)
            except ReminderError:
                continue
            found.append(app_commands.Choice(name=f"{one_line(text, 60)} → {spoken(moment, where)}", value=text))
        return found

    async def _mine(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        user_id = interaction.user.id
        try:
            where, _ = await self.service.busy(self.service.zone_of(user_id))
            found = [*await self.service.busy(self.service.store.waiting(user_id)),
                     *await self.service.busy(self.service.store.missed(user_id))]
        except ReminderError:
            return []
        names = [(reminder["id"], f"{spoken(moment, where) if (moment := due(reminder)) else 'Missed'} · "
                                  f"{one_line(reminder['text'], 60) or 'A message'}") for reminder in found]
        return [app_commands.Choice(name=name, value=str(number)) for number, name in names
                if current.casefold() in name.casefold()][:25]

    async def _zones(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        wanted, now = "_".join(current.casefold().split()), time.time()
        found = [name for name in zones() if wanted in name.casefold()][:24]
        choices = [app_commands.Choice(name=f"{name} (now {datetime.fromtimestamp(now, zone(name)):%H:%M})", value=name)
                   for name in found]
        return choices if wanted else [app_commands.Choice(name="The same as the server", value=SERVER), *choices]

    @staticmethod
    def _id(reminder: str) -> int:
        if not reminder.isascii() or not reminder.isdigit() or len(reminder) > 15:
            raise ReminderError("Choose one of the suggested reminders.")
        return int(reminder)

    # --------------------------------------------------------------- commands

    @app_commands.command(name="remind", description="Get a reminder at a time you choose")
    @app_commands.guild_only()
    @app_commands.describe(
        when="Such as 20m, in 2 hours, tomorrow 9:00, friday 18:00 or 24 dec 10:00",
        what="What to remind you of. Write \\n for a new line", repeat="How often. Otherwise only once",
        where="Otherwise in a direct message",
    )
    @app_commands.choices(repeat=CHOICES, where=PLACES)
    @app_commands.autocomplete(when=_whens)
    async def remind(self, interaction: discord.Interaction, when: str, what: app_commands.Range[str, 1, MAX_TEXT],
                     repeat: str = ONCE, where: str = "direct"):
        await interaction.response.defer(ephemeral=True, thinking=True)
        reminder = await self.service.busy(self.service.create(
            interaction.user, when, what, repeat="" if repeat == ONCE else repeat,
            channel=interaction.channel if where == "here" else None))
        await reply(interaction, confirmation(reminder))

    @reminders.command(name="list", description="Show your reminders")
    async def show(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        user_id = interaction.user.id
        waiting = await self.service.busy(self.service.store.waiting(user_id))
        missed = await self.service.busy(self.service.store.missed(user_id))
        where, own = await self.service.busy(self.service.zone_of(user_id))
        lines = []
        for reminder in [*waiting, *missed]:
            moment = due(reminder)
            line = f"🔔 {at(moment)}" if moment else f"⚠️ Missed <t:{reminder['last_at']}:R>"
            line += f"\n{plain(reminder['text'], 150) or reminder['link']}"
            line += f"\n-# {place(reminder).capitalize()}"
            if reminder["repeat"]:
                line += f" · {REPEATS[reminder['repeat']]}"
            if reminder["problem"]:
                line += f" · {reminder['problem']}"
            lines.append(line)
        if not lines:
            await reply(interaction, "You have no reminders. Make one with `/remind`.")
            return
        end = f"-# Your time zone is {where}{'' if own else ', the same as the server'}."
        text, left = "", len(lines)
        for line in lines:
            if len(text) + len(line) > 1800:
                text += f"\n… and {left} more."
                break
            text, left = f"{text}\n{line}", left - 1
        await reply(interaction, f"{text.strip()}\n{end}")

    @reminders.command(name="change", description="Change the time or the text of a reminder")
    @app_commands.describe(reminder="Which one", when="The new time, such as tomorrow 9:00", what="The new text",
                           repeat="How often")
    @app_commands.choices(repeat=CHOICES)
    @app_commands.autocomplete(reminder=_mine, when=_whens)
    async def change(self, interaction: discord.Interaction, reminder: str, when: str | None = None,
                     what: app_commands.Range[str, 1, MAX_TEXT] | None = None, repeat: str | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        changed = await self.service.busy(self.service.change(
            interaction.user, self._id(reminder), when, what, "" if repeat == ONCE else repeat))
        await reply(interaction, confirmation({**changed, "guessed": None}))

    @reminders.command(name="delete", description="Delete one of your reminders")
    @app_commands.describe(reminder="Which one")
    @app_commands.autocomplete(reminder=_mine)
    async def delete(self, interaction: discord.Interaction, reminder: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        gone = await self.service.busy(self.service.delete(self._id(reminder), interaction.user.id))
        await reply(interaction, f"✅ Deleted: {plain(gone['text'], 150) or gone['link']}")

    @reminders.command(name="clear", description="Delete all of your reminders")
    @app_commands.describe(confirm="Choose True. This cannot be undone")
    async def clear(self, interaction: discord.Interaction, confirm: bool):
        if not confirm:
            raise ReminderError("Nothing was deleted. Choose True to delete all of your reminders.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        count = await self.service.busy(self.service.delete_all(interaction.user.id))
        await reply(interaction, f"✅ Deleted {count} {'reminder' if count == 1 else 'reminders'}.")

    @reminders.command(name="timezone", description="Say where you live, so that times such as 18:00 are right")
    @app_commands.describe(name="Type a city, such as Berlin")
    @app_commands.autocomplete(name=_zones)
    async def timezone(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 64]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        name = await self.service.busy(self.service.set_zone(interaction.user.id, None if name == SERVER else name))
        now = datetime.fromtimestamp(time.time(), zone(name))
        await reply(interaction, f"✅ Your time zone is {name}, where it is {now:%H:%M} now. Reminders that you "
                                 "already have keep their time.")

    async def from_message(self, interaction: discord.Interaction, message: discord.Message):
        if self.service.stopping:
            raise ReminderError("The plugin is restarting. Try again in a moment.")
        await interaction.response.send_modal(MessageForm(self.service, message))

    # ---------------------------------------------------------------- buttons

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type is not discord.InteractionType.component:
            return
        custom_id = interaction.data.get("custom_id", "")
        if not custom_id.startswith(PREFIX):
            return
        action, _, number = custom_id.removeprefix(PREFIX).partition(":")
        try:
            await self._pressed(interaction, action, int(number))
        except Exception as error:
            await explain(interaction, error, self.service.log)

    async def _pressed(self, interaction: discord.Interaction, action: str, reminder_id: int):
        service, user_id = self.service, interaction.user.id
        if action == "show":
            await interaction.response.defer(ephemeral=True, thinking=True)
            reminder = await service.busy(service.own(user_id, reminder_id))
            now = time.time()
            await reply(interaction, None, embed=card(reminder, int(now), now), view=buttons(reminder))
        elif action == "stop":
            await interaction.response.defer(ephemeral=True, thinking=True)
            once_more = await service.busy(service.stop_repeating(user_id, reminder_id))
            await reply(interaction, "✅ It no longer repeats." + (
                " It still comes once more, because you put it off." if once_more else ""))
        elif action == "done":
            await interaction.response.defer()
            await service.busy(service.done(user_id, reminder_id))
            await self._finish(interaction, "✅ Done")
        elif action.startswith("snooze-") and (how := action.removeprefix("snooze-")) in SNOOZES:
            await interaction.response.defer()
            moment = await service.busy(service.snooze(user_id, reminder_id, how))
            await self._finish(interaction, f"💤 I will remind you again on {at(moment)}.")

    @staticmethod
    async def _finish(interaction: discord.Interaction, text: str):
        """Put what was decided in place of the buttons."""
        embeds = interaction.message.embeds
        embed = embeds[0].copy() if embeds else discord.Embed()
        embed.add_field(name="\u200b", value=text, inline=False)
        try:
            await interaction.edit_original_response(embed=embed, view=None)
        except discord.HTTPException:
            await reply(interaction, text)
