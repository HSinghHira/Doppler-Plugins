"""Slash commands, and the events that tell about messages."""

import discord
from discord import app_commands
from discord.ext import commands

from . import rules
from .errors import ReactError
from .service import MAX_PAUSE, ReactService

NO_MENTIONS = discord.AllowedMentions.none()
MAX_MESSAGE = 1900
Place = discord.TextChannel | discord.VoiceChannel | discord.StageChannel | discord.ForumChannel \
    | discord.CategoryChannel
EVERYTHING = "everything"
WHAT = [
    app_commands.Choice(name="Every message", value=EVERYTHING),
    *(app_commands.Choice(name=f"Messages with {text}", value=kind) for kind, text in rules.KINDS.items()),
]


async def reply(interaction: discord.Interaction, text: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(text, ephemeral=True, allowed_mentions=NO_MENTIONS)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def plain(text: str) -> str:
    return discord.utils.escape_markdown(text)


def name(rule: dict) -> str:
    """Names are formatted as text, and emojis are shown."""
    return plain(rule["name"]) if rule["name"] else " ".join(rule["emojis"][:5])


def in_one(lines: list[str], what: str) -> str:
    """As many lines as fit in one message."""
    text, left = "", len(lines)
    for line in lines:
        if len(text) + len(line) > MAX_MESSAGE:
            return f"{text}\n… and {left} more {what} on the dashboard page."
        text, left = f"{text}\n{line}".strip(), left - 1
    return text


class AutoReactCog(commands.Cog):
    auto_react = app_commands.Group(
        name="auto-react", description="Reactions that the bot adds by itself", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: ReactService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, ReactError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("An Auto React command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    async def _rules(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        # Two rules can have the same name, so each has its number in front.
        found = [(f"{number}. {rules.title(rule)}"[:100], rule["id"])
                 for number, rule in enumerate(await self.service.all_rules(), start=1)]
        return [app_commands.Choice(name=label, value=rule_id) for label, rule_id in found
                if current.casefold() in label.casefold()][:25]

    # --------------------------------------------------------------- commands

    @auto_react.command(name="add", description="Add a rule for reactions. The dashboard page has more choices")
    @app_commands.describe(
        emojis="Up to 20, with a space between them",
        channel="A channel, or a category with everything in it. This channel by default",
        what="Which messages get them. Every message by default",
        words="Only messages with one of these, separated by commas, such as gg, well done",
    )
    @app_commands.choices(what=WHAT)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def add(self, interaction: discord.Interaction, emojis: app_commands.Range[str, 1, 1000],
                  channel: Place | None = None, what: str = EVERYTHING,
                  words: app_commands.Range[str, 1, 1000] | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        here = interaction.channel
        if channel is None and isinstance(here, discord.Thread):
            here = here.parent
        place = channel or here
        rule = await self.service.save(None, {
            "emojis": emojis.replace(",", " ").split(), "channels": [str(place.id)],
            "what": [] if what == EVERYTHING else [what], "words": words.split(",") if words else [],
            # Somebody in a thread who names no channel means that thread as well.
            "threads": channel is None and isinstance(interaction.channel, discord.Thread),
        })
        problems = "".join(f"\n⚠️ {plain(problem)}" for problem in self.service.problems(rule))
        shown = " ".join(rule["emojis"])
        await reply(interaction, f"✅ New messages in {place.mention} that fit get {shown}{problems}")

    @auto_react.command(name="delete", description="Delete a rule. Reactions that are there already stay")
    @app_commands.describe(rule="The rule to delete")
    @app_commands.autocomplete(rule=_rules)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def delete(self, interaction: discord.Interaction, rule: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, f"✅ The rule {name(await self.service.delete(rule))} is deleted.")

    @auto_react.command(name="turn", description="Turn a rule on or off")
    @app_commands.describe(rule="The rule", on="Whether it adds reactions")
    @app_commands.autocomplete(rule=_rules)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def turn(self, interaction: discord.Interaction, rule: str, on: bool):
        await interaction.response.defer(ephemeral=True, thinking=True)
        changed = await self.service.turn(rule, on)
        await reply(interaction, f"✅ The rule {name(changed)} is turned {'on' if on else 'off'}.")

    @auto_react.command(name="list", description="Show the rules, and anything that is in the way")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def list_rules(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        overview = await self.service.overview()
        lines = [] if overview["active"] else ["⏸️ Auto React is turned off in the settings."]
        lines += [
            f"⏸️ <#{one['id']}> is paused" + (f" until <t:{int(one['until'])}:f>" if one["until"] else "")
            for one in overview["paused"]
        ]
        for number, rule in enumerate(overview["rules"], start=1):
            shown = " ".join(f"<#{channel_id}>" for channel_id in rule["channels"][:5])
            more = f" and {len(rule['channels']) - 5} more" if len(rule["channels"]) > 5 else ""
            title = f"**{plain(rule['name'])}** " if rule["name"] else ""
            lines.append(f"{'🟢' if rule['enabled'] else '⏸️'} {number}. {title}{' '.join(rule['emojis'])} in "
                         f"{'the whole server' if rule['everywhere'] else shown + more}")
            lines += [f"-# ⚠️ {plain(problem)}" for problem in rule["problems"]]
        if not overview["rules"]:
            lines.append("There are no rules yet. Use `/auto-react add` or the dashboard page.")
        await reply(interaction, in_one(lines, "lines"))

    @auto_react.command(name="pause", description="Add no reactions in a channel for a while")
    @app_commands.describe(channel="A channel, or a category with everything in it. This channel by default",
                           hours="For how long. Until you resume, if you leave this out")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def pause(self, interaction: discord.Interaction, channel: Place | None = None,
                    hours: app_commands.Range[int, 1, MAX_PAUSE] | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        place = channel or self._here(interaction)
        until = await self.service.pause(place.id, hours or 0)
        when = f"until <t:{int(until)}:f>" if until else "until you use `/auto-react resume`"
        await reply(interaction, f"✅ No reactions are added in {place.mention} {when}.")

    @auto_react.command(name="resume", description="Add reactions in a paused channel again")
    @app_commands.describe(channel="The channel or category. This channel by default")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def resume(self, interaction: discord.Interaction, channel: Place | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        place = channel or self._here(interaction)
        found = await self.service.resume(place.id)
        await reply(interaction, f"✅ Reactions are added in {place.mention} again." if found else
                    f"{place.mention} is not paused. Its category may be: `/auto-react list` shows it.")

    @staticmethod
    def _here(interaction: discord.Interaction):
        """A thread is paused together with its channel."""
        here = interaction.channel
        return here.parent or here if isinstance(here, discord.Thread) else here

    @auto_react.command(name="why", description="Find out why a message got reactions or not")
    @app_commands.describe(link="The message's link, from Copy Message Link")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def why(self, interaction: discord.Interaction, link: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        general, verdicts = await self.service.explain(link, interaction.user)
        if general:
            await reply(interaction, f"No rule applies. {general}")
            return
        lines = []
        for number, verdict in enumerate(verdicts, start=1):
            title = f"{number}. {plain(verdict['title'])}"
            notes = f" ({', '.join(verdict['notes'])})" if verdict["notes"] else ""
            lines.append(f"➖ {title}: {verdict['reason']}" if verdict["reason"] else f"✅ {title}: it fits{notes}.")
        await reply(interaction, in_one(lines, "rules") if lines else "There are no rules yet.")

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        await self._tell(self.service.wrote(message))

    # The raw events, because the others only cover messages the bot still remembers.
    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self._tell(self.service.deleted([payload.message_id]))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self._tell(self.service.deleted(payload.message_ids))

    @staticmethod
    async def _tell(work):
        try:
            await work
        except ReactError:
            pass  # The plugin is stopping.
