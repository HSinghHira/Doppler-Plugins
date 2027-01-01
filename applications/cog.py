"""Slash commands, forms and buttons."""

import discord
from discord import app_commands
from discord.ext import commands

from . import messages, spec
from .errors import ApplicationError
from .messages import NO_MENTIONS, PREFIX, excerpt, plain
from .service import MAX_NOTE, ApplicationService


async def reply(interaction: discord.Interaction, content: str | None = None, **options):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content, ephemeral=True, allowed_mentions=NO_MENTIONS, **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def explain(interaction: discord.Interaction, error: Exception, log):
    original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
    if isinstance(original, ApplicationError):
        await reply(interaction, f"❌ {original.message}")
    elif isinstance(original, app_commands.MissingPermissions):
        await reply(interaction, "❌ You need the Manage Server permission to do that.")
    else:
        log.error("A Staff Applications action failed.", exc_info=original)
        await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")


class _Form(discord.ui.Modal):
    def __init__(self, service: ApplicationService, title: str):
        super().__init__(title=excerpt(title, 45), timeout=3600)
        self.service = service
        service.open_views.add(self)

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await explain(interaction, error, self.service.log)


class ApplyForm(_Form):
    """Up to five of a position's questions. `given` holds the answers to those before."""

    def __init__(self, service: ApplicationService, position_id: int, position: dict, given: list[tuple[str, str]]):
        self.position_id, self.position, self.given = position_id, position, given
        questions = position["questions"]
        total = -(-len(questions) // spec.PER_FORM)
        part = f" ({len(given) // spec.PER_FORM + 1}/{total})" if total > 1 else ""
        super().__init__(service, position["name"] + part)
        self.questions = questions[len(given):len(given) + spec.PER_FORM]
        self.boxes = [self._box(question) for question in self.questions]
        for question, box in zip(self.questions, self.boxes, strict=True):
            self.add_item(discord.ui.Label(text=question["label"], description=question["hint"] or None, component=box))

    @staticmethod
    def _box(question: dict):
        if question["kind"] == "choice":
            return discord.ui.Select(
                placeholder="Choose an answer", required=question["required"],
                min_values=1 if question["required"] else 0,
                options=[discord.SelectOption(label=option, value=str(number))
                         for number, option in enumerate(question["options"])])
        long = question["kind"] == "long"
        return discord.ui.TextInput(
            style=discord.TextStyle.paragraph if long else discord.TextStyle.short, required=question["required"],
            max_length=spec.MAX_LONG if long else spec.MAX_SHORT)

    def _answer(self, question: dict, box) -> str:
        if question["kind"] == "choice":
            return question["options"][int(box.values[0])] if box.values else ""
        answer = box.value.strip()
        if question["required"] and not answer:     # Discord accepts spaces.
            raise ApplicationError(f"**{plain(question['label'])}** has no answer.")
        return answer

    async def on_submit(self, interaction: discord.Interaction):
        given = [*self.given, *((question["label"], self._answer(question, box))
                                for question, box in zip(self.questions, self.boxes, strict=True))]
        if len(given) < len(self.position["questions"]):
            # Discord does not open a form from a form, so a button has to be in between.
            left = len(self.position["questions"]) - len(given)
            await reply(interaction, f"Almost done: {left} more question{'s' if left != 1 else ''}. Your answers are "
                                     "not sent before the last one.",
                        view=Continue(self.service, self.position_id, self.position, given))
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.busy(self.service.submit(interaction.user, self.position_id, given))
        told = await self.service.settings.get("tell_member")
        await reply(interaction, "✅ Thank you! Staff will look at your application. "
                                 + ("The bot sends you a message when they have decided." if told
                                    else "Use `/application mine` to see what they decide."))


class Continue(discord.ui.View):
    def __init__(self, service: ApplicationService, position_id: int, position: dict, given: list[tuple[str, str]]):
        super().__init__(timeout=3600)
        self.service, self.next = service, (position_id, position, given)
        service.open_views.add(self)

    @discord.ui.button(label="Continue", style=discord.ButtonStyle.primary)
    async def go_on(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ApplyForm(self.service, *self.next))

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item):
        await explain(interaction, error, self.service.log)


class DecideForm(_Form):
    """Also asks for confirmation, because accepting somebody may make them a moderator."""

    def __init__(self, service: ApplicationService, application: dict, accept: bool):
        super().__init__(service, f"{'Accept' if accept else 'Reject'} {application['name']}")
        self.application_id, self.accept = application["id"], accept
        self.note = discord.ui.TextInput(style=discord.TextStyle.paragraph, required=False, max_length=MAX_NOTE)
        self.add_item(discord.ui.Label(text="Message to the member (optional)", component=self.note,
                                       description=f"For the position {application['position']}."))

    async def on_submit(self, interaction: discord.Interaction):
        if not await self.service.is_staff(interaction.user):
            raise ApplicationError("Only staff can decide about applications.", 403)
        await interaction.response.defer(ephemeral=True, thinking=True)
        decide = self.service.accept if self.accept else self.service.reject
        warning = await self.service.busy(decide(self.application_id, interaction.user, self.note.value))
        await reply(interaction, f"✅ {'Accepted' if self.accept else 'Rejected'}."
                                 + (f"\n⚠️ {warning}" if warning else ""))


class ApplicationsCog(commands.Cog):
    application = app_commands.Group(name="application", description="Your applications for the team", guild_only=True)
    admin = app_commands.Group(name="application-admin", description="Set up applications for the team",
                               guild_only=True, default_permissions=discord.Permissions(manage_guild=True))

    def __init__(self, service: ApplicationService):
        self.service = service

    def withdraw(self):
        """Remove what is registered, also when the rest could not be because another plugin has the name."""
        tree = self.service.bot.tree
        for command in self.__cog_app_commands__:
            if tree.get_command(command.name) is command:
                tree.remove_command(command.name)
        for name, listener in self.get_listeners():
            self.service.bot.remove_listener(listener, name)

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await explain(interaction, error, self.service.log)

    async def _open(self, interaction: discord.Interaction, position_id: int):
        position = await self.service.busy(self.service.may_apply(interaction.user, position_id))
        await interaction.response.send_modal(ApplyForm(self.service, position_id, position, []))

    def _find(self, wanted: str) -> int:
        for position_id, position in self.service.positions.items():
            if wanted == str(position_id) or wanted.strip().lower() == position["name"].lower():
                return position_id
        raise ApplicationError("There is no such position. Choose one from the list.", 404)

    def _offer(self, current: str, only_open: bool) -> list[app_commands.Choice[str]]:
        return [app_commands.Choice(name=messages.title(position), value=str(number))
                for number, position in self.service.positions.items()
                if (position["open"] or not only_open) and current.lower() in position["name"].lower()]

    # ---------------------------------------------------------------- members

    @app_commands.command(name="apply", description="Apply for this server's team")
    @app_commands.guild_only()
    @app_commands.describe(position="What you would like to do. Without it, you can choose")
    async def apply(self, interaction: discord.Interaction, position: str | None = None):
        if position is not None:
            await self._open(interaction, self._find(position))
            return
        opened = [number for number, found in self.service.positions.items() if found["open"]]
        if not opened:
            raise ApplicationError("Applications are closed at the moment.")
        if len(opened) == 1:
            await self._open(interaction, opened[0])
        else:
            await reply(interaction, "What would you like to apply for?",
                        view=messages.choices(self.service.positions))

    @apply.autocomplete("position")
    async def _open_positions(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return self._offer(current, True)

    @application.command(name="mine", description="Show your applications and what became of them")
    async def mine(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        lines = []
        for found in await self.service.busy(self.service.store.of_user(interaction.user.id, 10)):
            lines.append(f"- **{plain(found['position'])}**, <t:{found['created_at']}:d>: "
                         f"{messages.STATES[found['status']]}")
            if found["note"]:
                lines.append(f"  -# {excerpt(plain(found['note']), 120)}")
        await reply(interaction, "\n".join(lines) or "You have not applied for anything yet. Use `/apply`.")

    @application.command(name="withdraw", description="Take back an application that staff have not decided about")
    @app_commands.describe(application="Which one")
    async def take_back(self, interaction: discord.Interaction, application: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not application.isascii() or not application.isdigit() or len(application) > 18:
            raise ApplicationError("Choose an application from the list.")
        found = await self.service.busy(self.service.withdraw(interaction.user, int(application)))
        await reply(interaction, f"✅ Your application for **{plain(found['position'])}** is withdrawn.")

    @take_back.autocomplete("application")
    async def _my_waiting(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        waiting = await self.service.busy(self.service.store.waiting(interaction.user.id))
        return [app_commands.Choice(name=found["position"], value=str(found["id"])) for found in waiting
                if current.lower() in found["position"].lower()][:25]

    # ------------------------------------------------------------------ admin

    @admin.command(name="status", description="Show the positions and what is in the way")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        lines = []
        for position in self.service.positions.values():
            roles = " ".join(f"<@&{role_id}>" for role_id in position["roles"]) or "no role"
            state = "open" if position["open"] else "closed"
            lines.append(f"- **{plain(messages.title(position))}**: {state}, {roles}")
        counts = await self.service.busy(self.service.store.counts())
        lines.append(f"Waiting applications: {counts.get('waiting', 0)}")
        lines += [f"⚠️ {notice}" for notice in await self.service.busy(self.service.notices())]
        await reply(interaction, excerpt("\n".join(lines), 2000))

    @admin.command(name="panel", description="Post the panel with a button for each open position here")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def post_panel(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.busy(self.service.publish(interaction.channel_id))
        await reply(interaction, "✅ The panel is posted.")

    @admin.command(name="open", description="Let members apply for a position")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def open_position(self, interaction: discord.Interaction, position: str):
        await self._switch(interaction, position, True)

    @admin.command(name="close", description="Stop taking applications for a position")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def close_position(self, interaction: discord.Interaction, position: str):
        await self._switch(interaction, position, False)

    async def _switch(self, interaction: discord.Interaction, position: str, opened: bool):
        await interaction.response.defer(ephemeral=True, thinking=True)
        position_id = self._find(position)
        await self.service.busy(self.service.change_position(position_id, open=opened))
        name = plain(self.service.position(position_id)["name"])
        await reply(interaction, f"✅ Applications for **{name}** are {'open' if opened else 'closed'}.")

    @admin.command(name="role", description="Choose the role that accepted members get")
    @app_commands.describe(role="Replaces the roles of this position. Without it, accepted members get none")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def set_role(self, interaction: discord.Interaction, position: str, role: discord.Role | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        position_id = self._find(position)
        await self.service.busy(self.service.change_position(position_id, roles=[role.id] if role else []))
        name = plain(self.service.position(position_id)["name"])
        problem = self.service.role_problem(interaction.guild, role) if role else None
        await reply(interaction, f"✅ Accepted members for **{name}** get {role.mention if role else 'no role'}."
                                 + (f"\n⚠️ {problem}" if problem else ""))

    @open_position.autocomplete("position")
    @close_position.autocomplete("position")
    @set_role.autocomplete("position")
    async def _all_positions(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return self._offer(current, False)

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        try:
            await self.service.busy(self.service.left(member.id))
        except ApplicationError:
            pass    # Restarting. It is noticed after that.
        except Exception:
            self.service.log.exception("The applications of a member who left could not be closed.")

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
        if action == "apply":
            await self._open(interaction, number)
            return
        if not await self.service.is_staff(interaction.user):
            raise ApplicationError("Only staff can decide about applications.", 403)
        if action == "read":
            await self._read(interaction, number)
        elif action in ("accept", "reject"):
            application = await self.service.busy(self.service.undecided(number, interaction.user))
            await interaction.response.send_modal(DecideForm(self.service, application, action == "accept"))

    async def _read(self, interaction: discord.Interaction, number: int):
        await interaction.response.defer(ephemeral=True, thinking=True)
        application = await self.service.busy(self.service.store.get(number))
        if application is None or not application["answers"]:
            raise ApplicationError("The answers are deleted.", 404)
        for text in messages.pages(application["answers"]):
            await reply(interaction, embed=discord.Embed(description=text, colour=messages.BLUE))
