"""Slash commands, and the buttons below the giveaways."""

import time

import discord
from discord import app_commands
from discord.ext import commands

from .durations import parse
from .errors import GiveawayError
from .messages import ENTER, LEAVE, button, people
from .service import GiveawayService
from .spec import MAX_PRIZE, MAX_TEXT, MAX_WINNERS, NUMBERS

MAX_LEVEL, MAX_INVITES = NUMBERS["level"][1], NUMBERS["invites"][1]
NO_MENTIONS = discord.AllowedMentions.none()


async def reply(interaction: discord.Interaction, content: str, **options):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=NO_MENTIONS, **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def plain(text: str) -> str:
    return discord.utils.escape_markdown(text, ignore_links=False)


async def begin(interaction: discord.Interaction):
    """Check who asks, and give Discord time."""
    if not interaction.user.guild_permissions.manage_guild:
        raise GiveawayError("You need the Manage Server permission to do that.", 403)
    await interaction.response.defer(ephemeral=True, thinking=True)


def _id(giveaway: str) -> int:
    if not giveaway.isascii() or not giveaway.isdigit() or len(giveaway) > 15:
        raise GiveawayError("Choose one of the suggested giveaways.")
    return int(giveaway)


def _outcome(result: dict, winners: list[dict]) -> str:
    names = people(winner["id"] for winner in winners)
    text = f"✅ **{plain(result['prize'])}**: " + (f"won by {names}." if names else "nobody won.")
    return f"{text}\n⚠️ {plain(result['problem'])}" if result["problem"] else text


class GiveawayCog(commands.Cog):
    giveaway = app_commands.Group(
        name="giveaway", description="Giveaways that members enter with a button", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, service: GiveawayService):
        self.service = service

    async def _report(self, interaction: discord.Interaction, error: Exception):
        if isinstance(error, GiveawayError):
            await reply(interaction, f"❌ {error.message}")
        else:
            self.service.log.error("A giveaway action failed.", exc_info=error)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await self._report(interaction, getattr(error, "original", error))

    async def _suggest(self, interaction: discord.Interaction, status: str, current: str):
        if not interaction.user.guild_permissions.manage_guild:
            return []
        try:
            giveaways = await self.service.busy(self.service.store.all())
        except GiveawayError:
            return []   # The plugin is stopping.
        return [
            app_commands.Choice(name=found["spec"]["prize"][:100], value=str(found["id"]))
            for found in reversed(giveaways)
            if found["status"] == status and current.casefold() in found["spec"]["prize"].casefold()
        ][:25]

    async def _open(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return await self._suggest(interaction, "open", current)

    async def _ended(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return await self._suggest(interaction, "ended", current)

    # --------------------------------------------------------------- commands

    @giveaway.command(name="start", description="Start a giveaway. The dashboard page offers more choices")
    @app_commands.describe(
        prize="What members can win", duration="How long it runs, such as 12h, 3d or 1d 12h",
        winners="How many members win. Otherwise one", channel="Where to post it. Otherwise this channel",
        text="More about the prize. Write \\n for a new line", role="A role that members need to enter",
        level="The level members need, from the Levels plugin",
        invites="How many invites members need, from the Invite Tracker plugin", notify="A role to mention",
    )
    async def start(
        self, interaction: discord.Interaction, prize: app_commands.Range[str, 1, MAX_PRIZE], duration: str,
        winners: app_commands.Range[int, 1, MAX_WINNERS] = 1, channel: discord.TextChannel | None = None,
        text: app_commands.Range[str, 1, MAX_TEXT] | None = None, role: discord.Role | None = None,
        level: app_commands.Range[int, 1, MAX_LEVEL] | None = None,
        invites: app_commands.Range[int, 1, MAX_INVITES] | None = None, notify: discord.Role | None = None,
    ):
        await begin(interaction)
        channel = channel or interaction.channel
        # The bot may be allowed more than whoever asks it.
        permissions = channel.permissions_for(interaction.user)
        if not (permissions.view_channel and permissions.send_messages):
            raise GiveawayError(f"You cannot write in #{channel.name} yourself.", 403)
        mention = "none"
        if notify is not None:
            if not notify.mentionable and not permissions.mention_everyone:
                raise GiveawayError(f"You cannot mention {notify.name} yourself.", 403)
            mention = "everyone" if notify.is_default() else str(notify.id)
        started = await self.service.busy(self.service.start_new({
            "prize": prize, "text": (text or "").replace("\\n", "\n"), "channel_id": str(channel.id),
            "mention": mention, "winners": winners, "roles": [str(role.id)] if role else [],
            "level": level or 0, "invites": invites or 0,
        }, int(time.time()) + parse(duration), interaction.user.id))
        await reply(interaction, f"✅ The giveaway for **{plain(started['prize'])}** runs in <#{channel.id}> "
                                 f"until <t:{started['ends_at']}:f>.")

    @giveaway.command(name="list", description="Show all giveaways")
    async def show(self, interaction: discord.Interaction):
        await begin(interaction)
        overview = await self.service.busy(self.service.overview())
        lines = []
        for found in sorted(overview["giveaways"], key=lambda one: (one["status"] != "open", -one["ends_at"])):
            line = f"{found['entries']:,} entered · in #{found['channel'] or 'a deleted channel'}"
            if found["status"] == "open":
                line = f"🟢 **{plain(found['spec']['prize'])}** ends <t:{found['ends_at']}:R>\n-# {line}"
            elif found["status"] == "cancelled":
                line = f"🚫 **{plain(found['spec']['prize'])}** was cancelled\n-# {line}"
            else:
                names = people(winner["id"] for winner in found["winners"]) or "nobody"
                line = f"✅ **{plain(found['spec']['prize'])}** won by {names}\n-# {line}"
            lines.append(line + (f"\n-# ⚠️ {plain(found['problem'])}" if found["problem"] else ""))
        if not lines:
            lines = ["There is no giveaway yet. Use `/giveaway start` or the dashboard page."]
        if overview["hold_up"]:
            lines.insert(0, f"⚠️ {overview['hold_up']}")
        text, left = "", len(lines)
        for line in lines:
            if len(text) + len(line) > 1900:
                text += f"\n… and {left} more on the dashboard page."
                break
            text, left = f"{text}\n{line}", left - 1
        await reply(interaction, text.strip())

    @giveaway.command(name="end", description="End a giveaway now and draw the winners")
    @app_commands.describe(giveaway="Which one")
    @app_commands.autocomplete(giveaway=_open)
    async def end(self, interaction: discord.Interaction, giveaway: str):
        await begin(interaction)
        result = await self.service.busy(self.service.end(_id(giveaway)))
        await reply(interaction, _outcome(result, result["winners"]))

    @giveaway.command(name="reroll", description="Draw new winners for a giveaway that has ended")
    @app_commands.describe(giveaway="Which one", winner="Who to replace. Otherwise all winners are replaced")
    @app_commands.autocomplete(giveaway=_ended)
    async def reroll(self, interaction: discord.Interaction, giveaway: str, winner: discord.User | None = None):
        await begin(interaction)
        result = await self.service.busy(self.service.reroll(_id(giveaway), winner.id if winner else None))
        await reply(interaction, _outcome(result, result["new"]))

    @giveaway.command(name="cancel", description="Stop a giveaway without a winner")
    @app_commands.describe(giveaway="Which one")
    @app_commands.autocomplete(giveaway=_open)
    async def cancel(self, interaction: discord.Interaction, giveaway: str):
        await begin(interaction)
        prize = await self.service.busy(self.service.cancel(_id(giveaway)))
        await reply(interaction, f"✅ The giveaway for **{plain(prize)}** is cancelled.")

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
            giveaway_id = int(custom_id.rpartition(":")[2])
            if custom_id.startswith(ENTER):
                text = await self.service.busy(self.service.enter(interaction.user, giveaway_id))
                await reply(interaction, text, view=button(giveaway_id, leave=True))
            else:
                await reply(interaction, await self.service.busy(self.service.leave(interaction.user.id, giveaway_id)))
        except Exception as error:
            await self._report(interaction, error)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self._deleted(payload.channel_id, {payload.message_id})

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self._deleted(payload.channel_id, payload.message_ids)

    async def _deleted(self, channel_id: int, message_ids):
        try:
            await self.service.busy(self.service.messages_deleted(channel_id, message_ids))
        except GiveawayError:
            pass   # The plugin is stopping. It notices when it next updates the message.
