"""Slash commands, and the buttons, menus and form of the polls."""

import time

import discord
from discord import app_commands
from discord.ext import commands

from .errors import PollError
from .messages import (
    ADD,
    BALLOT,
    CLEAR,
    MINE,
    NEW,
    NO_MENTIONS,
    PICK,
    PREFIX,
    RANK,
    SAVE,
    VOTE,
    WHO,
    add_form,
    plain,
)
from .service import PollService
from .spec import MAX_QUESTION
from .store import OPEN, PLANNED
from .when import parse_length, parse_start

KINDS = {"one": ("choice", 1), "several": ("choice", 0), "rank": ("rank", 1), "rate5": ("rate", 1),
         "rate10": ("rate", 1)}


async def reply(interaction: discord.Interaction, content: str, view: discord.ui.View | None = None):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=NO_MENTIONS, **({"view": view} if view else {}))
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def change(interaction: discord.Interaction, content: str, view: discord.ui.View | None = None):
    """Change the private message that a button or menu is in."""
    try:
        await interaction.edit_original_response(content=content, view=view, allowed_mentions=NO_MENTIONS)
    except discord.HTTPException:
        pass


def is_staff(member) -> bool:
    permissions = member.guild_permissions
    return permissions.administrator or permissions.manage_messages or permissions.manage_guild


async def begin(interaction: discord.Interaction):
    """Check who asks, and give Discord time."""
    if not is_staff(interaction.user):
        raise PollError("You need the Manage Messages permission to do that.", 403)
    await interaction.response.defer(ephemeral=True, thinking=True)


def _id(poll: str) -> int:
    if not poll.isascii() or not poll.isdigit() or len(poll) > 15:
        raise PollError("Choose one of the suggested polls.")
    return int(poll)


def _numbers(text: str) -> list[int]:
    return [int(one) for one in text.split(".") if one]


def _typed(components) -> str:
    """What was written into a form with one field."""
    for part in components:
        inner = [part["component"]] if "component" in part else part.get("components", [])
        for field in inner:
            if field.get("custom_id") == "answer":
                return field.get("value") or ""
    return ""


class PollCog(commands.Cog):
    poll = app_commands.Group(
        name="poll", description="Polls that members vote in with buttons", guild_only=True,
        default_permissions=discord.Permissions(manage_messages=True),
    )

    def __init__(self, service: PollService):
        self.service = service

    async def _report(self, interaction: discord.Interaction, error: Exception):
        if isinstance(error, PollError):
            await reply(interaction, f"❌ {error.message}")
        else:
            self.service.log.error("A poll action failed.", exc_info=error)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await self._report(interaction, getattr(error, "original", error))

    async def _suggest(self, interaction: discord.Interaction, current: str, *states) -> list[app_commands.Choice[str]]:
        if not is_staff(interaction.user):
            return []
        try:
            polls = await self.service.busy(self.service.store.all())
        except PollError:
            return []   # The plugin is stopping.
        return [
            app_commands.Choice(name=found["spec"]["question"][:100], value=str(found["id"]))
            for found in reversed(polls)
            if found["status"] in states and current.casefold() in found["spec"]["question"].casefold()
        ][:25]

    async def _open(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return await self._suggest(interaction, current, OPEN)

    async def _unfinished(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return await self._suggest(interaction, current, OPEN, PLANNED)

    # --------------------------------------------------------------- commands

    @app_commands.command(name="polls", description="Show the polls that are running and where you can still vote")
    @app_commands.guild_only()
    async def polls(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        polls = await self.service.busy(self.service.running(interaction.user))
        text, left = "", len(polls)
        for found in polls:
            ends = f"ends <t:{found['ends_at']}:R>" if found["ends_at"] else "no end"
            own = "✅ You voted" if found["voted"] else "You have not voted"
            line = f"🗳️ **{plain(found['spec']['question'])}**\n-# {own} · {ends} · [Open]({found['link']})\n"
            if len(text) + len(line) > 1900:
                text += f"… and {left} more."
                break
            text, left = f"{text}{line}", left - 1
        await reply(interaction, text or "There are no polls at the moment.")

    @poll.command(name="create", description="Create a poll. The dashboard page offers more choices")
    @app_commands.describe(
        question="What you want to know", answers="Separated by | such as: Pizza | Pasta | Salad. Not for a rating",
        kind="How members vote. Otherwise they choose one answer",
        length="How long it runs, such as 12h, 3d or 1w. 0 for no end. Otherwise 1 day",
        votes="Who sees who voted for what. Otherwise nobody", results="When members see the result. Otherwise always",
        add="Whether members can add answers", channel="Where to post it. Otherwise this channel",
        role="The role that members need to vote", notify="A role to mention",
        start="When to post it, such as friday 20:00 or in 3h. Otherwise now",
    )
    @app_commands.choices(
        kind=[app_commands.Choice(name=name, value=value) for name, value in (
            ("Choose one answer", "one"), ("Choose several answers", "several"), ("Put the answers in order", "rank"),
            ("Rate from 1 to 5", "rate5"), ("Rate from 1 to 10", "rate10"))],
        votes=[app_commands.Choice(name=name, value=value) for name, value in (
            ("Nobody: anonymous", "anonymous"), ("Staff, on the dashboard", "staff"), ("Everybody", "public"))],
        results=[app_commands.Choice(name=name, value=value) for name, value in (
            ("Always", "live"), ("After they have voted", "voted"), ("When the poll is over", "end"))],
    )
    async def create(
        self, interaction: discord.Interaction, question: app_commands.Range[str, 1, MAX_QUESTION],
        answers: str = "", kind: str = "one", length: str = "1d", votes: str = "anonymous", results: str = "live",
        add: bool = False, channel: discord.TextChannel | None = None, role: discord.Role | None = None,
        notify: discord.Role | None = None, start: str | None = None,
    ):
        await begin(interaction)
        channel = channel or interaction.channel
        # The bot may be allowed more than whoever asks it.
        permissions = channel.permissions_for(interaction.user)
        if not (permissions.view_channel and permissions.send_messages):
            raise PollError(f"You cannot write in #{channel.name} yourself.", 403)
        mention = "none"
        if notify is not None:
            if not notify.mentionable and not permissions.mention_everyone:
                raise PollError(f"You cannot mention {notify.name} yourself.", 403)
            mention = "everyone" if notify.is_default() else str(notify.id)
        starts_at = None
        if start:
            starts_at = parse_start(start, (await self.service.busy(self.service.config())).where, time.time())
        name, most = KINDS[kind]
        created = await self.service.busy(self.service.create({
            "question": question, "options": [{"text": text} for text in answers.split("|") if text.strip()],
            "kind": name, "most": most, "scale": 10 if kind == "rate10" else 5, "suggest": add, "privacy": votes,
            "results": results, "channel_id": str(channel.id), "mention": mention,
            "roles": [str(role.id)] if role else [],
            "length": 0 if length.strip() == "0" else parse_length(length) // 60,
        }, starts_at, interaction.user.id))
        when = f"is planned for <t:{starts_at}:F> in" if starts_at else "is posted in"
        await reply(interaction, f"✅ **{plain(created['question'])}** {when} <#{channel.id}>.")

    @poll.command(name="end", description="End a poll now and announce the result")
    @app_commands.describe(poll="Which one")
    @app_commands.autocomplete(poll=_open)
    async def end(self, interaction: discord.Interaction, poll: str):
        await begin(interaction)
        ended = await self.service.busy(self.service.end(_id(poll)))
        problem = f"\n⚠️ {ended['problem']}" if ended["problem"] else ""
        await reply(interaction, f"✅ **{plain(ended['question'])}** is over.\n{plain(ended['result'])}{problem}")

    @poll.command(name="cancel", description="Call off a poll without a result")
    @app_commands.describe(poll="Which one")
    @app_commands.autocomplete(poll=_unfinished)
    async def cancel(self, interaction: discord.Interaction, poll: str):
        await begin(interaction)
        question = await self.service.busy(self.service.cancel(_id(poll)))
        await reply(interaction, f"✅ **{plain(question)}** is cancelled.")

    # ------------------------------------------------- buttons, menus, the form

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        kinds = (discord.InteractionType.component, discord.InteractionType.modal_submit)
        if interaction.type not in kinds:
            return
        custom_id = (interaction.data or {}).get("custom_id", "")
        if not custom_id.startswith(PREFIX):
            return
        try:
            action, _, chosen = custom_id.removeprefix(PREFIX).partition(":")
            number, _, chosen = chosen.partition(":")
            await self._answer(interaction, f"{PREFIX}{action}:", int(number), chosen)
        except Exception as error:
            await self._report(interaction, error)

    async def _answer(self, interaction: discord.Interaction, action: str, poll_id: int, chosen: str):
        service, member = self.service, interaction.user
        if action == ADD:
            # A form has to be the first answer, so this cannot wait.
            await interaction.response.send_modal(add_form(await service.busy(service.may_add(member, poll_id))))
            return
        if action in (PICK, RANK, SAVE, CLEAR):
            await interaction.response.defer()
            values = [int(value) for value in interaction.data.get("values", [])]
            view = None
            if action == PICK:
                text = await service.busy(service.vote(member, poll_id, values))
            elif action == SAVE:
                text = await service.busy(service.vote(member, poll_id, _numbers(chosen)))
            elif action == CLEAR:
                text = await service.busy(service.clear(member, poll_id))
            else:
                text, view = await service.busy(service.ballot(member, poll_id, [*_numbers(chosen), *values]))
            await change(interaction, text, view)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        view = None
        if action == VOTE:
            text = await service.busy(service.press(member, poll_id, int(chosen)))
        elif action == BALLOT:
            text, view = await service.busy(service.ballot(member, poll_id))
        elif action == MINE:
            text, view = await service.busy(service.mine(member, poll_id))
        elif action == WHO:
            text = await service.busy(service.who(member, poll_id))
        elif action == NEW:
            text = await service.busy(service.add_answer(member, poll_id, _typed(interaction.data["components"])))
        else:
            raise PollError("This button is out of date.")
        await reply(interaction, text, view)

    # ----------------------------------------------------------------- events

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
        except PollError:
            pass   # The plugin is stopping. It notices after the next start.
