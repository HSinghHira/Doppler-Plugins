"""Slash commands, forms and buttons."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import SuggestionError
from .messages import NO_MENTIONS, PREFIX, excerpt, issue_link, plain, state
from .service import MAX_ANSWER, MAX_TEXT, MAX_TITLE, NEXT, SuggestionService

CHOICES = {"open": "Open for votes", "approved": "Approve", "declined": "Decline", "done": "Done"}
WITH_ISSUE = "approved+issue"


async def reply(interaction: discord.Interaction, content: str, **options):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=NO_MENTIONS, **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def explain(interaction: discord.Interaction, error: Exception, log):
    original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
    if isinstance(original, SuggestionError):
        await reply(interaction, f"❌ {original.message}")
    elif isinstance(original, app_commands.MissingPermissions):
        await reply(interaction, "❌ You need the Manage Server permission to do that.")
    else:
        log.error("A Suggestions action failed.", exc_info=original)
        await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")


def result(idea: dict) -> str:
    """What staff are told after deciding."""
    answer = f"Idea #{idea['id']} is now: {state(idea)}."
    if link := issue_link(idea):
        return f"{answer} GitHub issue {link}."
    return f"{answer}\n-# ⚠️ Not on GitHub yet: {idea['issue_problem']}" if idea["issue_problem"] else answer


class _Form(discord.ui.Modal):
    def __init__(self, service: SuggestionService, title: str):
        super().__init__(title=title, timeout=3600)
        self.service = service
        service.forms.add(self)

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await explain(interaction, error, self.service.log)


class IdeaForm(_Form):
    def __init__(self, service: SuggestionService, categories: list[str], named: bool):
        super().__init__(service, "Suggest something")
        self.category = None
        if categories:
            self.category = discord.ui.Select(placeholder="Choose a category", options=[
                discord.SelectOption(label=name, value=str(number), default=len(categories) == 1)
                for number, name in enumerate(categories)])
            self.categories = categories
            self.add_item(discord.ui.Label(text="Category", component=self.category))
        self.heading = discord.ui.TextInput(max_length=MAX_TITLE, placeholder="Your idea in a few words")
        self.content = discord.ui.TextInput(style=discord.TextStyle.paragraph, max_length=MAX_TEXT,
                                            placeholder="What would you like, and why would it be good?")
        self.add_item(discord.ui.Label(text="Title", component=self.heading))
        # Whoever writes should know who will see it before they do.
        self.add_item(discord.ui.Label(
            text="Description", component=self.content,
            description="Others see your name next to it." if named else "Only staff can see that it is from you."))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        category = self.categories[int(self.category.values[0])] if self.category else ""
        idea = await self.service.busy(self.service.submit(
            interaction.user, self.heading.value, self.content.value, category))
        if idea["status"] == "waiting":
            answer = "✅ Thank you! Staff will look at your idea before others can see it."
        elif idea["message"]:
            answer = f"✅ Thank you! Your idea is #{idea['id']}: {self.service.url(idea)}"
        else:
            answer = "⚠️ Your idea is saved, but the bot could not post it. Staff can do that on the dashboard."
        await reply(interaction, answer)


class DecideForm(_Form):
    """What staff make of an idea, with an answer to everybody."""

    def __init__(self, service: SuggestionService, idea: dict, github: bool, only: str = ""):
        super().__init__(service, f"Idea #{idea['id']}")
        self.idea, self.only, self.decision = idea, only, None
        if not only:
            options = []
            for status in NEXT[idea["status"]]:
                options.append(discord.SelectOption(label=CHOICES[status], value=status))
                if status == "approved" and github and not idea["issue"]:
                    options.append(discord.SelectOption(label="Approve and create a GitHub issue", value=WITH_ISSUE))
            self.decision = discord.ui.Select(placeholder="Choose", options=options)
            self.add_item(discord.ui.Label(text="Decision", component=self.decision))
        self.answer = discord.ui.TextInput(style=discord.TextStyle.paragraph, required=False, max_length=MAX_ANSWER)
        self.add_item(discord.ui.Label(
            text="Answer (optional)", component=self.answer,
            description="Sent to the member, if authors are kept up to date." if only
            else "Shown below the idea, where everybody can read it."))

    async def on_submit(self, interaction: discord.Interaction):
        if not await self.service.is_staff(interaction.user):
            raise SuggestionError("Only staff can do that.", 403)
        await interaction.response.defer(ephemeral=True, thinking=True)
        choice = self.only or self.decision.values[0]
        idea = await self.service.busy(self.service.decide(
            self.idea["id"], "approved" if choice == WITH_ISSUE else choice, self.answer.value,
            seen=self.idea["status"], who=interaction.user.display_name, actor=interaction.user.id,
            issue=choice == WITH_ISSUE))
        await reply(interaction, result(idea))


class SuggestionsCog(commands.Cog):
    suggestion = app_commands.Group(name="suggestion", description="Ideas for this server", guild_only=True)

    def __init__(self, service: SuggestionService):
        self.service = service

    def withdraw(self):
        """Remove what is registered, also when the rest could not be because another plugin has the name."""
        tree = self.service.bot.tree
        for command in self.__cog_app_commands__:
            if tree.get_command(command.name) is command:
                tree.remove_command(command.name)
        for listener in (self.on_interaction, self.on_raw_message_delete, self.on_raw_bulk_message_delete):
            self.service.bot.remove_listener(listener)

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await explain(interaction, error, self.service.log)

    async def _open(self, interaction: discord.Interaction):
        await self.service.busy(self.service.may_suggest(interaction.user))
        await interaction.response.send_modal(IdeaForm(
            self.service, await self.service.categories(), await self.service.settings.get("show_author")))

    # --------------------------------------------------------------- commands

    @app_commands.command(name="suggest", description="Suggest something. Others can vote on it")
    @app_commands.guild_only()
    async def suggest(self, interaction: discord.Interaction):
        await self._open(interaction)

    async def _list(self, interaction: discord.Interaction, ideas: list[dict], nothing: str, *, states: bool):
        lines = []
        for idea in ideas:
            title, url = excerpt(plain(idea["title"]), 80), self.service.url(idea)
            lines.append(f"- **#{idea['id']}** {title} · 👍 {idea['up']} · 👎 {idea['down']}"
                         + (f" · {state(idea)}" if states else "") + (f" · {url}" if url else ""))
        text = ""
        for line in lines:       # A title can be longer than it looks once it is escaped.
            if len(text) + len(line) < 2000:
                text += f"{line}\n"
        await reply(interaction, text.strip() or nothing, suppress_embeds=True)

    @suggestion.command(name="top", description="Show the open ideas with the most votes")
    async def top(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        ideas = await self.service.busy(self.service.top(interaction.user, 10))
        await self._list(interaction, ideas, "There are no open ideas. Use `/suggest` to send one.", states=False)

    @suggestion.command(name="mine", description="Show your last ideas and what became of them")
    async def mine(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        ideas = await self.service.busy(self.service.store.of_user(interaction.user.id, 10))
        await self._list(interaction, ideas, "You have not sent an idea yet. Use `/suggest`.", states=True)

    @suggestion.command(name="delete", description="Delete one of your ideas that staff have not decided about yet")
    @app_commands.describe(number="The number of the idea, which is below it")
    async def delete(self, interaction: discord.Interaction, number: app_commands.Range[int, 1, 2**53]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.busy(self.service.delete(number, interaction.user))
        await reply(interaction, f"✅ Idea #{number} is deleted.")

    @app_commands.command(name="suggestion-panel", description="Post a button here with which members can send ideas")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def panel(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.busy(self.service.publish(interaction.channel_id))
        await reply(interaction, "✅ The panel is posted. Its text can be changed on the dashboard page.")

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

    async def _pressed(self, interaction: discord.Interaction, action: str, number: int):
        if action == "new":
            await self._open(interaction)
            return
        if action in ("up", "down"):
            vote = await self.service.busy(self.service.vote(interaction.user, number, 1 if action == "up" else -1))
            await reply(interaction, {
                1: "👍 You voted for this idea. Press again to take it back.",
                -1: "👎 You voted against this idea. Press again to take it back.",
                0: "Your vote is taken back.",
            }[vote])
            return
        if not await self.service.is_staff(interaction.user):
            raise SuggestionError("Only staff can decide about ideas.", 403)
        idea = await self.service.busy(self.service.store.get(number))
        if idea is None:
            raise SuggestionError("That idea does not exist any more.", 404)
        if action == "decide":
            github = await self.service.busy(self.service.github_state())
            await interaction.response.send_modal(
                DecideForm(self.service, idea, github["ready"] and github["form_exists"]))
        elif action == "refuse":
            await interaction.response.send_modal(DecideForm(self.service, idea, False, only="declined"))
        elif action == "show":
            await interaction.response.defer(ephemeral=True, thinking=True)
            idea = await self.service.busy(self.service.decide(
                number, "open", seen="waiting", who=interaction.user.display_name, actor=interaction.user.id))
            await reply(interaction, result(idea) if idea["message"] else
                        "⚠️ The idea is let through, but the bot could not post it. The dashboard page says why.")

    # -------------------------------------------------------- deleted messages

    async def _gone(self, numbers):
        if not self.service.stopping:
            await self.service.busy(self.service.store.gone(numbers))

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self._gone([payload.message_id])

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self._gone(list(payload.message_ids))
