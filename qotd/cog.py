"""Slash commands, forms and buttons."""

import discord
from discord import app_commands
from discord.ext import commands

from .errors import QotdError
from .library import parse
from .messages import NO_MENTIONS, PREFIX, excerpt, honest, plain
from .service import (
    GENERAL,
    MAX_ANSWER,
    MAX_ANSWERS,
    MAX_CATEGORY,
    MAX_PAUSE,
    MAX_REASON,
    MAX_TEXT,
    MIN_TEXT,
    QotdService,
)

MAX_LINES = MAX_ANSWERS * (MAX_ANSWER + 1)


async def reply(interaction: discord.Interaction, content: str, **options):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=NO_MENTIONS, **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def explain(interaction: discord.Interaction, error: Exception, log):
    original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
    if isinstance(original, QotdError):
        await reply(interaction, f"❌ {original.message}")
    elif isinstance(original, app_commands.MissingPermissions):
        await reply(interaction, "❌ You need the Manage Server permission to do that.")
    else:
        log.error("A Question of the Day action failed.", exc_info=original)
        await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")


class _Form(discord.ui.Modal):
    def __init__(self, service: QotdService, title: str):
        super().__init__(title=title, timeout=3600)
        self.service = service
        service.forms.add(self)

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await explain(interaction, error, self.service.log)

    async def _staff_only(self, interaction: discord.Interaction):
        """Somebody may have lost the role while the form was open."""
        if not await self.service.is_staff(interaction.user):
            raise QotdError("Only staff can do that.", 403)
        await interaction.response.defer(ephemeral=True, thinking=True)


def _inputs(form: _Form, question: dict | None = None):
    """The fields for a question and its answers."""
    form.question = discord.ui.TextInput(min_length=MIN_TEXT, max_length=MAX_TEXT, style=discord.TextStyle.paragraph,
                                         default=question and question["text"])
    form.answers = discord.ui.TextInput(
        style=discord.TextStyle.paragraph, required=False, max_length=MAX_LINES,
        default="\n".join(question["answers"]) if question else None)
    form.add_item(discord.ui.Label(text="Question", component=form.question))
    form.add_item(discord.ui.Label(text="Answers to vote for (optional)", component=form.answers,
                                   description=f"One per line, 2 to {MAX_ANSWERS}. They become a poll."))


class SuggestForm(_Form):
    def __init__(self, service: QotdService):
        super().__init__(service, "Suggest a question")
        _inputs(self)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        question = await self.service.busy(self.service.suggest(
            interaction.user, self.question.value, self.answers.value.splitlines()))
        await reply(interaction, "✅ Thank you! Staff will look at your question." if question["status"] == "waiting"
                    else "✅ Thank you! Your question is on the list.")


class EditForm(_Form):
    """For staff, before they approve a question."""

    def __init__(self, service: QotdService, question: dict):
        super().__init__(service, "Edit the question")
        self.number = question["id"]
        _inputs(self, question)
        self.category = discord.ui.TextInput(max_length=MAX_CATEGORY, default=question["category"])
        self.add_item(discord.ui.Label(text="Category", component=self.category))

    async def on_submit(self, interaction: discord.Interaction):
        await self._staff_only(interaction)
        question = await self.service.busy(self.service.change(
            self.number, self.question.value, self.category.value, self.answers.value.splitlines()))
        await reply(interaction, "✅ Changed. It still has to be approved." if question["status"] == "waiting"
                    else "✅ Changed.")


class DenyForm(_Form):
    def __init__(self, service: QotdService, number: int):
        super().__init__(service, "Deny the question")
        self.number = number
        self.reason = discord.ui.TextInput(style=discord.TextStyle.paragraph, required=False, max_length=MAX_REASON)
        self.add_item(discord.ui.Label(text="Reason (optional)", component=self.reason,
                                       description="Sent to the member, if members are told."))

    async def on_submit(self, interaction: discord.Interaction):
        await self._staff_only(interaction)
        await self.service.busy(self.service.decide(
            self.number, False, reason=self.reason.value, who=interaction.user.display_name))
        await reply(interaction, "✅ Denied.")


class QotdCog(commands.Cog):
    qotd = app_commands.Group(name="qotd", description="The question of the day", guild_only=True)
    admin = app_commands.Group(name="qotd-admin", description="Manage the question of the day", guild_only=True,
                               default_permissions=discord.Permissions(manage_guild=True))

    def __init__(self, service: QotdService):
        self.service = service

    def withdraw(self):
        """Remove what is registered, also when the rest could not be because another plugin has the name."""
        tree = self.service.bot.tree
        for command in self.__cog_app_commands__:
            if tree.get_command(command.name) is command:
                tree.remove_command(command.name)
        for listener in (self.on_interaction, self.on_message, self.on_raw_poll_vote_add):
            self.service.bot.remove_listener(listener)

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await explain(interaction, error, self.service.log)

    # ---------------------------------------------------------------- members

    async def _suggest(self, interaction: discord.Interaction):
        await self.service.busy(self.service.may_suggest(interaction.user))
        await interaction.response.send_modal(SuggestForm(self.service))

    async def _streak(self, interaction: discord.Interaction, member):
        found = await self.service.busy(self.service.standing(member))
        mine = member.id == interaction.user.id
        who = "You have" if mine else f"**{plain(member.display_name)}** has"
        if not found["answers"]:
            text = f"{who} not answered a question yet."
        else:
            times = "question" if found["answers"] == 1 else "questions"
            text = (f"🔥 {who} a streak of **{found['streak']}**. Best: {found['best']}. "
                    f"Answered: {found['answers']} {times}.")
        if mine and found["open"] and await self.service.settings.get("streaks"):
            text += "\nYou have answered the newest question." if found["answered"] else \
                f"\nThe newest question still waits for your answer: {found['url']}"
        await reply(interaction, text)

    @qotd.command(name="suggest", description="Suggest a question")
    async def suggest(self, interaction: discord.Interaction):
        await self._suggest(interaction)

    @qotd.command(name="streak", description="Show how many questions in a row you have answered")
    @app_commands.describe(member="Somebody else")
    async def streak(self, interaction: discord.Interaction, member: discord.Member | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self._streak(interaction, member or interaction.user)

    @qotd.command(name="top", description="Show who answers the most questions")
    @app_commands.describe(by="What counts")
    @app_commands.choices(by=[app_commands.Choice(name="Questions in a row", value="streak"),
                              app_commands.Choice(name="All answers", value="answers")])
    async def top(self, interaction: discord.Interaction, by: str = "streak"):
        await interaction.response.defer(ephemeral=True, thinking=True)
        people = await self.service.busy(self.service.top(by, 10))
        word = "in a row" if by == "streak" else "answered"
        lines = [f"{place}. **{plain(excerpt(person['name'], 32))}** · {person[by]} {word}"
                 for place, person in enumerate(people, start=1)]
        await reply(interaction, "\n".join(lines) or "Nobody has a streak right now." if by == "streak" or lines
                    else "Nobody has answered a question yet.")

    # ------------------------------------------------------------------ staff

    async def _begin(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)

    @admin.command(name="post", description="Ask the next question now. The schedule goes on as planned")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def post(self, interaction: discord.Interaction):
        await self._begin(interaction)
        done = await self.service.busy(self.service.ask())
        await reply(interaction, f"✅ Question #{done['number']} is asked: {done['url']}"
                    + (f"\n⚠️ {done['problem']}" if done["problem"] else ""))

    @admin.command(name="skip", description="Leave out the next question until all others were asked")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def skip(self, interaction: discord.Interaction):
        await self._begin(interaction)
        question = await self.service.busy(self.service.skip())
        await reply(interaction, f"✅ Left out: {honest(question['text'])}")

    @admin.command(name="add", description="Add a question")
    @app_commands.describe(question="What to ask", answers="Answers for a poll, such as: Yes | No",
                           category="Shown below the question", ask_next="Ask it before all others")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def add(self, interaction: discord.Interaction, question: app_commands.Range[str, MIN_TEXT, MAX_TEXT],
                  answers: str = "", category: app_commands.Range[str, 1, MAX_CATEGORY] = GENERAL,
                  ask_next: bool = False):
        await self._begin(interaction)
        first, more = parse(answers)
        found = await self.service.busy(self.service.add(
            question, category, [first, *more] if first else more, first=ask_next))
        await reply(interaction, f"✅ Added{' as the next one' if ask_next else ''}: {honest(found['text'])}")

    @admin.command(name="queue", description="Show the next questions")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def queue(self, interaction: discord.Interaction):
        await self._begin(interaction)
        when = await self.service.busy(self.service.when())
        questions = await self.service.busy(self.service.upcoming(5))
        left = (await self.service.busy(self.service.store.counts()))["upcoming"]
        if when["paused"]:
            head = f"⏸️ Paused until <t:{when['until']}:f>." if when["until"] else "⏸️ Paused."
        elif when["next_at"]:
            head = f"The next question comes <t:{when['next_at']}:R>."
        else:
            head = "Nothing is planned. The dashboard page says why."
        lines = [f"{place}. {honest(question['text'])}" for place, question in enumerate(questions, start=1)]
        await reply(interaction, "\n".join([f"{head} {left} left in this round.", *lines]))

    @admin.command(name="pause", description="Ask nothing for a while. Nobody loses their streak")
    @app_commands.describe(days="For how many days. Without this, until you resume")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def pause(self, interaction: discord.Interaction, days: app_commands.Range[int, 0, MAX_PAUSE] = 0):
        await self._begin(interaction)
        await self.service.busy(self.service.pause(days))
        await reply(interaction, f"⏸️ Paused for {days} day{'s' if days != 1 else ''}." if days
                    else "⏸️ Paused until you use `/qotd-admin resume`.")

    @admin.command(name="resume", description="Go on asking questions")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def resume(self, interaction: discord.Interaction):
        await self._begin(interaction)
        next_at = await self.service.busy(self.service.resume())
        await reply(interaction, f"▶️ The next question comes <t:{next_at}:R>.")

    # ----------------------------------------------------------------- events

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
            await self._suggest(interaction)
            return
        if action == "streak":
            await self._streak(interaction, interaction.user)
            return
        if not await self.service.is_staff(interaction.user):
            raise QotdError("Only staff can decide about questions.", 403)
        question = await self.service.busy(self.service.store.get(number))
        if question is None or question["status"] != "waiting":
            raise QotdError("Somebody has already decided about this question.", 409)
        if action == "edit":
            await interaction.response.send_modal(EditForm(self.service, question))
        elif action == "deny":
            await interaction.response.send_modal(DenyForm(self.service, number))
        elif action in ("approve", "first"):
            await self._begin(interaction)
            await self.service.busy(self.service.decide(
                number, True, first=action == "first", who=interaction.user.display_name))
            await reply(interaction, "✅ Approved. It is the next question." if action == "first" else "✅ Approved.")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if self.service.is_answer(message) and not self.service.stopping:
            await self.service.quietly(self.service.heard(message.author))

    @commands.Cog.listener()
    async def on_raw_poll_vote_add(self, payload: discord.RawPollVoteActionEvent):
        if not self.service.stopping:
            await self.service.quietly(self.service.voted(payload.message_id, payload.user_id))
