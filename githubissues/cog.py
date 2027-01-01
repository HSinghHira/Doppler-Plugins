"""Slash commands, the entry in a message's menu, forms and buttons."""

import discord
from discord import app_commands
from discord.ext import commands

from . import spec
from .errors import IssueError
from .messages import NO_MENTIONS, PREFIX, choices, plain, state
from .service import IssueService
from .text import excerpt, one_line

MENU = "Create GitHub issue"


async def reply(interaction: discord.Interaction, content: str, **options):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=NO_MENTIONS, **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def explain(interaction: discord.Interaction, error: Exception, log):
    original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
    if isinstance(original, IssueError):
        await reply(interaction, f"❌ {original.message}")
    elif isinstance(original, app_commands.MissingPermissions):
        await reply(interaction, "❌ You need the Manage Server permission to do that.")
    else:
        log.error("A GitHub Issues Writer action failed.", exc_info=original)
        await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")


def result(report: dict, staff: bool) -> str:
    """What whoever sent a report is told."""
    if report["status"] == "waiting":
        return "✅ Thank you! Staff will look at your report before it goes to GitHub."
    if report["status"] == "open":
        note = f"\n-# ⚠️ {report['problem']}" if staff and report["problem"] else ""
        return f"✅ Created issue [#{report['number']}]({report['url']}) in {report['repository']}.{note}"
    why = f" {report['problem']}" if staff else ""
    if report["status"] == "failed":
        return f"⚠️ Your report is saved, but GitHub did not accept it.{why or ' Staff can see why.'}"
    return f"⚠️ Your report is saved, but could not be sent to GitHub yet. The bot keeps trying.{why}"


class _Form(discord.ui.Modal):
    def __init__(self, service: IssueService, title: str):
        super().__init__(title=excerpt(title, 45), timeout=3600)
        self.service = service
        service.forms.add(self)

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await explain(interaction, error, self.service.log)

    async def _submit(self, interaction: discord.Interaction, kind, title, answers, **options):
        await interaction.response.defer(ephemeral=True, thinking=True)
        report = await self.service.busy(self.service.submit(interaction.user, kind, title, answers, **options))
        await reply(interaction, result(report, await self.service.is_staff(interaction.user)))


def notice(named: bool) -> str:
    """Whoever writes should know where it ends up before they do."""
    return f"This goes to GitHub. Your name {'on this server is' if named else 'is not'} shown there."


def category(kinds: dict[int, dict], chosen: bool) -> discord.ui.Select:
    """A menu of the kinds of reports. `chosen` selects the first one from the start."""
    return discord.ui.Select(placeholder="Choose a category", options=[
        discord.SelectOption(label=kind["name"], value=str(kind_id), emoji=kind["emoji"] or None,
                             default=chosen and position == 0)
        for position, (kind_id, kind) in enumerate(kinds.items())
    ])


class ShortForm(_Form):
    """Category, title and message, whatever the kind of report."""

    def __init__(self, service: IssueService, named: bool):
        super().__init__(service, "Create a report")
        self.kinds = dict(service.kinds)
        self.chosen = category(self.kinds, len(self.kinds) == 1)
        self.heading = discord.ui.TextInput(max_length=spec.MAX_TITLE, placeholder="In a few words")
        self.content = discord.ui.TextInput(style=discord.TextStyle.paragraph, max_length=spec.MAX_ANSWER,
                                            placeholder="What happened, or what would you like to have?")
        self.add_item(discord.ui.Label(text="Category", component=self.chosen))
        self.add_item(discord.ui.Label(text="Title", component=self.heading))
        self.add_item(discord.ui.Label(text="Message", component=self.content, description=notice(named)))

    async def on_submit(self, interaction: discord.Interaction):
        kind = self.kinds[int(self.chosen.values[0])]
        await self._submit(interaction, kind, self.heading.value, [("", self.content.value)])


class ReportForm(_Form):
    """The questions of one kind of report."""

    def __init__(self, service: IssueService, kind: dict, named: bool):
        super().__init__(service, kind["name"])
        self.kind = kind
        self.heading = discord.ui.TextInput(max_length=spec.MAX_TITLE)
        self.add_item(discord.ui.Label(text="Title", component=self.heading, description=notice(named)))
        self.answers = []
        for question in kind["questions"]:
            box = discord.ui.TextInput(
                style=discord.TextStyle.paragraph if question["long"] else discord.TextStyle.short,
                placeholder=question["hint"] or None, required=question["required"],
                max_length=spec.MAX_ANSWER if question["long"] else 300,
            )
            self.answers.append(box)
            self.add_item(discord.ui.Label(text=question["label"], component=box))

    async def on_submit(self, interaction: discord.Interaction):
        answers = [(question["label"], box.value)
                   for question, box in zip(self.kind["questions"], self.answers, strict=True)]
        await self._submit(interaction, self.kind, self.heading.value, answers)


class MessageForm(_Form):
    """Makes an issue from a message that somebody wrote."""

    def __init__(self, service: IssueService, message: discord.Message):
        super().__init__(service, MENU)
        self.message = message
        written = message.clean_content
        first = next((line for line in written.splitlines() if line.strip()), "")
        self.kinds = dict(service.kinds)
        self.chosen = category(self.kinds, True)
        self.heading = discord.ui.TextInput(default=excerpt(one_line(first), 100) or None, max_length=spec.MAX_TITLE)
        files = [f"- {attachment.filename}" for attachment in message.attachments]
        attached = "\n\nFiles in Discord:\n" + "\n".join(files) if files else ""
        content = excerpt(written, spec.MAX_ANSWER - len(attached)) + attached
        self.content = discord.ui.TextInput(style=discord.TextStyle.paragraph, default=content.strip() or None,
                                            max_length=spec.MAX_ANSWER)
        self.add_item(discord.ui.Label(text="Category", component=self.chosen))
        self.add_item(discord.ui.Label(text="Title", component=self.heading))
        self.add_item(discord.ui.Label(
            text="Text", component=self.content, description="Goes to GitHub as it is here. Remove what is private."))

    async def on_submit(self, interaction: discord.Interaction):
        if not await self.service.is_staff(interaction.user):
            raise IssueError("Only staff can do that.", 403)
        kind = self.kinds[int(self.chosen.values[0])]
        await self._submit(interaction, kind, self.heading.value, [("", self.content.value)],
                           source=self.message.jump_url, author=self.message.author)


class RejectForm(_Form):
    def __init__(self, service: IssueService, report_id: int):
        super().__init__(service, "Reject report")
        self.report_id = report_id
        self.reason = discord.ui.TextInput(required=False, max_length=500)
        self.add_item(discord.ui.Label(text="Reason (optional)", component=self.reason,
                                       description="Sent to the member, if they are kept up to date."))

    async def on_submit(self, interaction: discord.Interaction):
        if not await self.service.is_staff(interaction.user):
            raise IssueError("Only staff can do that.", 403)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.busy(self.service.reject(
            self.report_id, interaction.user.display_name, self.reason.value))
        await reply(interaction, "✅ The report is rejected.")


class IssuesCog(commands.Cog):
    issue = app_commands.Group(name="issue", description="Report a bug or an idea to GitHub", guild_only=True)

    def __init__(self, service: IssueService):
        self.service = service
        self.menu = app_commands.ContextMenu(name=MENU, callback=self.from_message)
        self.menu.guild_only = True
        self.menu.default_permissions = discord.Permissions(manage_messages=True)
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

    async def _open(self, interaction: discord.Interaction, kind: dict | None):
        """The form of a kind, or without one the short form, which asks for it."""
        await self.service.busy(self.service.may_report(interaction.user))
        named = await self.service.settings.get("show_name")
        await interaction.response.send_modal(
            ReportForm(self.service, kind, named) if kind else ShortForm(self.service, named))

    # --------------------------------------------------------------- commands

    @issue.command(name="new", description="Report something. It becomes an issue on GitHub")
    @app_commands.describe(kind="What kind of report. Without it, you can choose")
    async def new(self, interaction: discord.Interaction, kind: str | None = None):
        kinds = self.service.kinds
        if kind is not None:
            found = next((spec for number, spec in kinds.items()
                          if kind == str(number) or kind.strip().lower() == spec["name"].lower()), None)
            if found is None:
                raise IssueError("There is no such kind of report. Choose one from the list.")
            await self._open(interaction, found)
        elif (await self.service.busy(self.service.panel()))["style"] == "one":
            await self._open(interaction, None)
        elif len(kinds) == 1:
            await self._open(interaction, next(iter(kinds.values())))
        else:
            await reply(interaction, "What would you like to report?", view=choices(kinds))

    @new.autocomplete("kind")
    async def _kinds(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return [app_commands.Choice(name=f"{kind['emoji']} {kind['name']}".strip(), value=str(number))
                for number, kind in self.service.kinds.items() if current.lower() in kind["name"].lower()]

    @issue.command(name="mine", description="Show your last reports and what became of them")
    async def mine(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        reports = await self.service.busy(self.service.store.of_user(interaction.user.id, 10))
        lines = []
        for report in reports:
            number = f"[#{report['number']}]({report['url']}) " if report["number"] else ""
            lines.append(f"- {number}{excerpt(plain(report['title']), 80)} · {state(report)}")
        await reply(interaction, "\n".join(lines) or "You have not reported anything yet. Use `/issue new`.")

    @app_commands.command(name="issue-panel", description="Post buttons here with which members can report something")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def panel(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.busy(self.service.publish(interaction.channel_id))
        await reply(interaction, "✅ The panel is posted. Its text can be changed on the dashboard page.")

    async def from_message(self, interaction: discord.Interaction, message: discord.Message):
        if not await self.service.is_staff(interaction.user):
            raise IssueError("Only staff can do that. Use `/issue new` to report something yourself.", 403)
        await self.service.busy(self.service.may_report(interaction.user))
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

    async def _pressed(self, interaction: discord.Interaction, action: str, number: int):
        if action == "report":
            await self._open(interaction, None)
            return
        if action == "new":
            await self._open(interaction, self.service.kind(number))
            return
        if not await self.service.is_staff(interaction.user):
            raise IssueError("Only staff can decide about reports.", 403)
        if action == "reject":
            await interaction.response.send_modal(RejectForm(self.service, number))
        elif action == "accept":
            await interaction.response.defer(ephemeral=True, thinking=True)
            report = await self.service.busy(self.service.accept(number, interaction.user.display_name))
            await reply(interaction, result(report, True).replace("Your report", "The report"))
