"""Slash commands, the buttons below alerts, and the events that are watched."""

import discord
from discord import AuditLogAction, app_commands
from discord.ext import commands

from .errors import GuardError
from .messages import PREFIX, plain, removal_buttons
from .service import GuardService

WATCHED = {
    AuditLogAction.channel_delete: "channels_deleted", AuditLogAction.channel_create: "channels_created",
    AuditLogAction.role_delete: "roles_deleted", AuditLogAction.webhook_create: "webhooks_created",
    AuditLogAction.ban: "bans", AuditLogAction.kick: "kicks", AuditLogAction.member_prune: "kicks",
}
# Commands that ban or kick on behalf of staff, of our Moderation and of the official one.
COMMANDS = {"ban": "bans", "kick": "kicks"}


async def reply(interaction: discord.Interaction, content: str, view: discord.ui.View | None = None):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        options = {"view": view} if view else {}
        await send(content[:2000], ephemeral=True, **options, allowed_mentions=discord.AllowedMentions.none())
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

    # ------------------------------------------------------------- raid mode

    # Part of /guard, so its name is not one that other plugins have to avoid.
    raid = app_commands.Group(parent=guard, name="raid", description="When many accounts join at once")

    @raid.command(name="on", description="Pause invites and slow the chat down for a while")
    @app_commands.describe(minutes="When it ends by itself. Otherwise the time from the settings")
    async def raid_on(self, interaction: discord.Interaction,
                      minutes: app_commands.Range[int, 5, 1430] | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self._raid_on(interaction, minutes)

    @raid.command(name="off", description="End raid mode and put everything back")
    async def raid_off(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self._raid_off(interaction)

    @raid.command(name="remove", description="Kick or ban everybody who joined in the last raid, after asking")
    async def raid_remove(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        raids = await self.service.store.raids(1)
        if not raids:
            raise GuardError("There has been no raid. Use `/guard raid on` first.", 404)
        await self._raid_ask(interaction, raids[0]["id"])

    @staticmethod
    def _may_raid(interaction):
        if not interaction.user.guild_permissions.manage_guild:
            raise GuardError("You need the Manage Server permission to do that.", 403)

    async def _raid_on(self, interaction, minutes: int | None = None):
        self._may_raid(interaction)
        raid = await self.service.busy(self.service.raid.turn_on(interaction.user.display_name, minutes))
        problem = f"\n⚠️ {raid['problem']}" if raid["problem"] else ""
        await reply(interaction, f"✅ Raid mode is on until <t:{raid['until_at']}:t>.{problem}")

    async def _raid_off(self, interaction, number: int | None = None):
        self._may_raid(interaction)
        result = await self.service.busy(self.service.raid.end(interaction.user.display_name, number))
        await reply(interaction, f"⚠️ {result['problem']}" if result["problem"]
                    else "✅ Raid mode is over. Everything is being put back.")

    async def _raid_ask(self, interaction, number: int):
        rights = interaction.user.guild_permissions
        if not (rights.kick_members or rights.ban_members):
            raise GuardError("You need the Kick Members or Ban Members permission to do that.", 403)
        found = await self.service.raid.members(number)
        names = [entry["name"] for entry in found["members"] if entry["status"] == "here" and not entry["obstacle"]]
        if not names:
            raise GuardError("There is nobody left to remove.", 409)
        shown = ", ".join(plain(name, 32) for name in names[:20])
        more = f" and {len(names) - 20} more" if len(names) > 20 else ""
        await reply(
            interaction, f"Remove **{len(names)}** {'member' if len(names) == 1 else 'members'} who joined in this "
            f"raid? {shown}{more}\n-# Staff and trusted accounts stay. To keep others as well, use the dashboard page. "
            "Bans can be taken back there, kicks cannot.", removal_buttons(number, found["last"]))

    async def _raid_remove(self, interaction, how: str, number: int, last: int):
        count = await self.service.busy(self.service.raid.remove(number, how, last, user=interaction.user))
        await reply(interaction, f"✅ Removing {count} {'member' if count == 1 else 'members'}. The alert shows when "
                                 "it is done.")

    @staticmethod
    def _released(result: dict) -> str:
        return " ".join((f"✅ Released {plain(result['name'])}.", *result["notes"]))

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type is not discord.InteractionType.component:
            return
        custom_id = interaction.data.get("custom_id", "")
        if not custom_id.startswith(PREFIX):
            return
        action, *numbers = custom_id.removeprefix(PREFIX).split(":")
        try:
            number, last = int(numbers[0]), int(numbers[-1])
            await interaction.response.defer(ephemeral=True, thinking=True)
            if action == "raid-on":
                return await self._raid_on(interaction)
            if action == "raid-off":
                return await self._raid_off(interaction, number)
            if action == "raid-ask":
                return await self._raid_ask(interaction, number)
            if action in ("raid-ban", "raid-kick"):
                return await self._raid_remove(interaction, action.removeprefix("raid-"), number, last)
            result = await self.service.busy(
                self.service.release(number, interaction.user.display_name, interaction.user))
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
    async def on_member_join(self, member: discord.Member):
        await self._watch(self.service.raid.joined(member))

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent):
        await self._watch(self.service.raid.left(payload.guild_id, payload.user.id))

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
