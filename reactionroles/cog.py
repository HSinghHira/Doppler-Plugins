"""Slash commands, button presses and Discord events."""

import discord
from discord import app_commands
from discord.ext import commands

from .panel import (
    BUTTONS,
    DROPDOWN,
    MAX_DESCRIPTION,
    MAX_LABEL,
    MAX_ROLE_DESCRIPTION,
    MAX_ROLES,
    MAX_TITLE,
    PREFIX,
    REACTIONS,
    RoleError,
)
from .service import NO_MENTIONS, ReactionRolesService

STYLES = [
    app_commands.Choice(name="Emoji reactions", value=REACTIONS),
    app_commands.Choice(name="A button for each role", value=BUTTONS),
    app_commands.Choice(name="Dropdown menu", value=DROPDOWN),
]
ACTIONS = [
    app_commands.Choice(name="Gives the role", value="give"),
    app_commands.Choice(name="Takes the role away", value="remove"),
]
MAX_MESSAGE = 2000
MAX_MESSAGES = 5


async def reply(interaction: discord.Interaction, text: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(text[:MAX_MESSAGE], ephemeral=True, allowed_mentions=NO_MENTIONS)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def in_messages(lines: list[str]) -> list[str]:
    """Join lines into as few messages as Discord's length limit allows."""
    messages = [""]
    for line in lines:
        if len(messages[-1]) + len(line) + 1 > MAX_MESSAGE:
            messages.append("")
        messages[-1] = f"{messages[-1]}\n{line}".strip()
    if len(messages) > MAX_MESSAGES:
        messages = [*messages[:MAX_MESSAGES], "There is more, but it does not fit here."]
    return messages


def preview(interaction: discord.Interaction):
    """Shows staff what a panel will look like. Raises when Discord refuses it."""
    async def show(embed: discord.Embed, view: discord.ui.View | None, files: list[discord.File]):
        options = {"view": view} if view else {}
        await interaction.followup.send(
            "Preview:", embed=embed, files=files, ephemeral=True, allowed_mentions=NO_MENTIONS, **options
        )
    return show


class ReactionRolesCog(commands.Cog):
    panels = app_commands.Group(
        name="role-panel", description="Panels where members choose their own roles", guild_only=True,
        default_permissions=discord.Permissions(manage_roles=True),
    )

    def __init__(self, service: ReactionRolesService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Roles permission to do that.")
        else:
            await self._report(interaction, original)

    async def _report(self, interaction: discord.Interaction, error: Exception):
        if isinstance(error, RoleError):
            await reply(interaction, f"❌ {error.message}")
            return
        self.service.log.error("A Reaction Roles action failed.", exc_info=error)
        await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    # --------------------------------------------------------------- commands

    async def _titles(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        try:
            return [app_commands.Choice(name=title, value=title) for title in await self.service.titles(current)]
        except RoleError:
            return []  # The plugin is restarting.

    @panels.command(name="create", description="Create a panel. Members see it once you post it")
    @app_commands.describe(
        title="Shown at the top, and used to pick the panel in other commands",
        description="Text below the title. Type \\n for a new line",
        style="How members choose. Buttons by default",
        limit="How many of the roles a member can have. 1 swaps them; 0 means no limit",
        colour="Such as #5865F2",
    )
    @app_commands.choices(style=STYLES)
    @app_commands.checks.has_permissions(manage_roles=True)
    async def create(
        self, interaction: discord.Interaction, title: app_commands.Range[str, 1, MAX_TITLE],
        description: app_commands.Range[str, 1, MAX_DESCRIPTION] = "", style: str = BUTTONS,
        limit: app_commands.Range[int, 0, MAX_ROLES] = 0, colour: str | None = None,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.create(
            preview(interaction), title, description, style, limit, colour
        ))

    @panels.command(name="edit", description="Change a panel. A posted one is updated right away")
    @app_commands.describe(
        panel="The panel to change", title="A new title",
        description="New text below the title. Type \\n for a new line, or - to remove the text",
        style="How members choose",
        limit="How many of the roles a member can have. 1 swaps them; 0 means no limit",
        colour="Such as #5865F2",
    )
    @app_commands.choices(style=STYLES)
    @app_commands.autocomplete(panel=_titles)
    @app_commands.checks.has_permissions(manage_roles=True)
    async def edit(
        self, interaction: discord.Interaction, panel: str,
        title: app_commands.Range[str, 1, MAX_TITLE] | None = None,
        description: app_commands.Range[str, 1, MAX_DESCRIPTION] | None = None, style: str | None = None,
        limit: app_commands.Range[int, 0, MAX_ROLES] | None = None, colour: str | None = None,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.edit(
            preview(interaction), panel, title, description, style, limit, colour
        ))

    @panels.command(name="add-role", description="Add a role to a panel, or change how it is shown there")
    @app_commands.describe(
        panel="The panel", role="The role that members can take or lose",
        action="Whether choosing it gives the role or takes it away. Gives it by default",
        label="Text to show instead of the role's name. - goes back to the name",
        emoji="The emoji to react with, or to show on the button. - removes it",
        description="A few words about the role. - removes them",
    )
    @app_commands.choices(action=ACTIONS)
    @app_commands.autocomplete(panel=_titles)
    @app_commands.checks.has_permissions(manage_roles=True)
    async def add_role(
        self, interaction: discord.Interaction, panel: str, role: discord.Role, action: str = "give",
        label: app_commands.Range[str, 1, MAX_LABEL] | None = None, emoji: str | None = None,
        description: app_commands.Range[str, 1, MAX_ROLE_DESCRIPTION] | None = None,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.add_role(
            preview(interaction), interaction.user, panel, role, action == "remove", label, emoji, description
        ))

    @panels.command(name="remove-role", description="Take a role off a panel. Members who have it keep it")
    @app_commands.describe(panel="The panel", role="The role to take off")
    @app_commands.autocomplete(panel=_titles)
    @app_commands.checks.has_permissions(manage_roles=True)
    async def remove_role(self, interaction: discord.Interaction, panel: str, role: discord.Role):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.remove_role(preview(interaction), panel, role))

    @panels.command(name="post", description="Post a panel in this channel, and remove it from where it was before")
    @app_commands.describe(panel="The panel to post")
    @app_commands.autocomplete(panel=_titles)
    @app_commands.checks.has_permissions(manage_roles=True)
    async def post(self, interaction: discord.Interaction, panel: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.post(interaction.channel, panel))

    @panels.command(name="delete", description="Delete a panel and its message. Members keep their roles")
    @app_commands.describe(panel="The panel to delete", confirm="Set to True to go ahead")
    @app_commands.autocomplete(panel=_titles)
    @app_commands.checks.has_permissions(manage_roles=True)
    async def delete(self, interaction: discord.Interaction, panel: str, confirm: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.delete(panel, confirm))

    @panels.command(name="list", description="Show every panel, its roles, and anything that is in the way")
    @app_commands.checks.has_permissions(manage_roles=True)
    async def list_panels(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        for text in in_messages(await self.service.overview()):
            await reply(interaction, text)

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type is not discord.InteractionType.component:
            return
        custom_id = interaction.data.get("custom_id", "")
        if not custom_id.startswith(PREFIX):
            return
        action, _, value = custom_id.removeprefix(PREFIX).partition(":")
        try:
            await self._pressed(interaction, action, value)
        except Exception as error:
            await self._report(interaction, error)

    async def _pressed(self, interaction: discord.Interaction, action: str, value: str):
        user_id = interaction.user.id
        if action in ("role", "drop"):
            await interaction.response.defer(ephemeral=True, thinking=True)
            key = -int(value) if action == "drop" else int(value)
            await reply(interaction, await self.service.toggle(user_id, interaction.message.id, key))
        elif action == "open":
            await interaction.response.defer(ephemeral=True, thinking=True)
            text, view = await self.service.open_menu(user_id, interaction.message.id)
            await interaction.followup.send(text, view=view, ephemeral=True, allowed_mentions=NO_MENTIONS)
        elif action == "choose":
            await interaction.response.defer()
            offered = {
                int(option.value) for row in interaction.message.components for menu in row.children
                for option in menu.options
            }
            chosen = {int(value) for value in interaction.data.get("values", ())}
            text, view = await self.service.choose(user_id, int(value), offered, chosen)
            await interaction.edit_original_response(content=text, view=view, allowed_mentions=NO_MENTIONS)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if payload.guild_id and payload.user_id != self.service.bot.user.id:
            await self._reaction(self.service.reacted(
                payload.user_id, payload.channel_id, payload.message_id, str(payload.emoji)
            ))

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        if payload.guild_id and payload.user_id != self.service.bot.user.id:
            await self._reaction(self.service.unreacted(payload.user_id, payload.message_id, str(payload.emoji)))

    async def _reaction(self, work):
        try:
            await work
        except RoleError as error:
            self.service.log.info("A reaction could not be handled: %s", error.message)

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role):
        if before.name != after.name:
            await self._role_changed(after)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role):
        await self._role_changed(role)

    async def _role_changed(self, role: discord.Role):
        try:
            await self.service.role_changed(role.id)
        except RoleError as error:
            self.service.log.info("The panels do not show a role change yet: %s", error.message)
