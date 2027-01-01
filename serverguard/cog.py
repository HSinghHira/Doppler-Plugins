"""Slash commands, the buttons below alerts, and the events that are watched."""

import discord
from discord import AuditLogAction, app_commands
from discord.ext import commands

from .errors import GuardError
from .messages import PREFIX, plain
from .service import GuardService

WATCHED = {
    AuditLogAction.channel_delete: "channels_deleted", AuditLogAction.channel_create: "channels_created",
    AuditLogAction.role_delete: "roles_deleted", AuditLogAction.webhook_create: "webhooks_created",
    AuditLogAction.ban: "bans", AuditLogAction.kick: "kicks", AuditLogAction.member_prune: "kicks",
}
# Commands that ban or kick on behalf of staff, of our Moderation and of the official one.
COMMANDS = {"ban": "bans", "kick": "kicks"}


async def reply(interaction: discord.Interaction, content: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


async def explain(interaction: discord.Interaction, error: Exception, log):
    original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
    if isinstance(original, GuardError):
        await reply(interaction, f"❌ {original.message}")
    elif isinstance(original, app_commands.MissingPermissions):
        await reply(interaction, "❌ You need the Timeout Members permission to do that.")
    else:
        log.error("A Server Guard command or button failed.", exc_info=original)
        await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")


def label_of(entry: discord.AuditLogEntry) -> str:
    """What an entry is about, in a few characters."""
    if entry.action is AuditLogAction.member_prune:
        return "pruned inactive members"
    if entry.action in (AuditLogAction.ban, AuditLogAction.kick):
        target = entry.target
        return str(getattr(target, "name", None) or getattr(target, "id", ""))
    deleted = entry.action in (AuditLogAction.channel_delete, AuditLogAction.role_delete)
    changes = entry.before if deleted else entry.after
    name = getattr(changes, "name", None) or ""
    sign = {"channels_deleted": "#", "channels_created": "#", "roles_deleted": "@"}.get(WATCHED[entry.action], "")
    return f"{sign}{name}" if name else ""


class GuardCog(commands.Cog):
    guard = app_commands.Group(
        name="guard", description="Protection against hacked accounts", guild_only=True,
        default_permissions=discord.Permissions(moderate_members=True),
    )

    def __init__(self, service: GuardService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await explain(interaction, error, self.service.log)

    @guard.command(name="status", description="Show what is protected, and anything that is in the way")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await self.service.busy(self.service.status()))

    @guard.command(name="release", description="Give an account back what Server Guard took from it")
    @app_commands.describe(account="Who was stopped. For banned accounts, their ID")
    @app_commands.checks.has_permissions(moderate_members=True)
    async def release(self, interaction: discord.Interaction, account: discord.User):
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.service.busy(
            self.service.release_account(account.id, interaction.user.display_name, interaction.user))
        await reply(interaction, self._released(result))

    @staticmethod
    def _released(result: dict) -> str:
        return " ".join((f"✅ Released {plain(result['name'])}.", *result["notes"]))

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type is not discord.InteractionType.component:
            return
        action, _, number = interaction.data.get("custom_id", "").removeprefix(PREFIX).partition(":")
        if not interaction.data.get("custom_id", "").startswith(PREFIX) or action != "release" or not number.isdigit():
            return
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            result = await self.service.busy(
                self.service.release(int(number), interaction.user.display_name, interaction.user))
            await reply(interaction, self._released(result))
        except Exception as error:
            await explain(interaction, error, self.service.log)

    async def _watch(self, work):
        """A watched event. While the plugin stops, nothing new is started."""
        try:
            await self.service.busy(work)
        except GuardError:
            pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        await self._watch(self.service.wrote(message))

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        kind = WATCHED.get(entry.action)
        guild = self.service.guild
        if kind is None or guild is None or entry.guild.id != guild.id:
            return
        amount = getattr(entry.extra, "members_removed", 1) if entry.action is AuditLogAction.member_prune else 1
        await self._watch(self.service.acted(entry.user_id, kind, label_of(entry), amount))

    @commands.Cog.listener()
    async def on_app_command_completion(self, interaction: discord.Interaction, command):
        """Discord names the bot for these in its audit log, so that somebody could hide behind it."""
        kind = COMMANDS.get(command.qualified_name)
        if kind is None or interaction.guild is None:
            return
        target = next((value for _, value in interaction.namespace if hasattr(value, "display_name")), None)
        await self._watch(self.service.acted(interaction.user.id, kind, str(getattr(target, "name", ""))))
