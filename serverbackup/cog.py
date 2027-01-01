"""Slash commands. Everything here is for administrators."""

import discord
from discord import app_commands
from discord.ext import commands

from .compare import CHANGED, DELETED, HOLDERS, ROLE
from .errors import BackupError
from .service import MAX_NAME, BackupService, many

LINES = 15


async def reply(interaction: discord.Interaction, content: str):
    """Answer privately, whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    try:
        await send(content[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


def plain(text: str) -> str:
    return discord.utils.escape_markdown(text, ignore_links=False)


async def begin(interaction: discord.Interaction):
    # A backup can bring back permissions, so nothing less than this is enough.
    if not interaction.user.guild_permissions.administrator:
        raise BackupError("You need Administrator for this.", 403)
    await interaction.response.defer(ephemeral=True, thinking=True)


def title(backup: dict) -> str:
    name = f" · {plain(backup['name'])}" if backup["name"] else ""
    return f"**#{backup['id']}** <t:{backup['created_at']}:f>{name}"


class BackupCog(commands.Cog):
    backup = app_commands.Group(
        name="backup", description="Save the server's roles and channels, and bring back what was deleted",
        guild_only=True, default_permissions=discord.Permissions(administrator=True),
    )

    def __init__(self, service: BackupService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, BackupError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("A Server Backup command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    async def _newest(self, number: int | None) -> int:
        if number is not None:
            return number
        if (latest := await self.service.store.latest()) is None:
            raise BackupError("There is no backup yet. Make one with `/backup create`.")
        return latest[0]["id"]

    @backup.command(name="create", description="Make a backup now. It is kept until you delete it")
    @app_commands.describe(name="To recognise it by, such as: before the redesign")
    async def create(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, MAX_NAME] | None = None):
        await begin(interaction)
        made = await self.service.busy(self.service.create(name or ""))
        await reply(interaction, f"✅ Saved {many(made['roles'], 'role')} and {many(made['channels'], 'channel')} as "
                                 f"backup #{made['id']}. Messages are not part of it.")

    @backup.command(name="list", description="Show the newest backups and a running restore")
    async def list_backups(self, interaction: discord.Interaction):
        await begin(interaction)
        overview = await self.service.busy(self.service.overview())
        lines = [f"⚠️ {text}" for text in (overview["problem"], *overview["trouble"]) if text]
        if running := overview["running"]:
            lines.append(f"⏳ Restoring #{running['backup_id']}: step {running['done']} of {running['total']}.")
        elif last := overview["last"]:
            report = last["report"]
            words = {"done": "finished", "stopped": "was stopped"}.get(last["status"], "was interrupted")
            lines.append(f"The last restore {words} <t:{last['finished_at']}:R>."
                         + (f" {many(len(report['failed']), 'thing')} did not work, as the dashboard shows."
                            if report.get("failed") else ""))
        lines += [title(backup) for backup in overview["backups"][:LINES]] or ["There is no backup yet."]
        if overview["next_at"]:
            lines.append(f"Next one <t:{overview['next_at']}:R>.")
        await reply(interaction, "\n".join(lines))

    @backup.command(name="check", description="Show what was deleted or changed since a backup")
    @app_commands.describe(number="The number of the backup. Without it, the newest")
    async def check(self, interaction: discord.Interaction, number: int | None = None):
        await begin(interaction)
        backup, comparison = await self.service.busy(self.service.compare(await self._newest(number)))
        lines = [title(backup)]
        for state, heading in ((DELETED, "Deleted"), (CHANGED, "Changed")):
            items = [item for item in comparison.items if item.state == state and item.type != HOLDERS]
            names = [("@" if item.type == ROLE else "#") + plain(item.saved["name"]) for item in items]
            more = f" and {len(names) - 40} more" if len(names) > 40 else ""
            lines.append(f"**{heading}:** {', '.join(names[:40]) or 'nothing'}{more}"[:900])
        if comparison.deleted:
            lines.append(f"Bring back what was deleted with `/backup restore number:{backup['id']}`.")
        await reply(interaction, "\n".join(lines))

    @backup.command(name="restore", description="Bring back the channels and roles that were deleted since a backup")
    @app_commands.describe(number="The number of the backup", confirm="Choose True to go ahead")
    async def restore(self, interaction: discord.Interaction, number: int, confirm: bool = False):
        await begin(interaction)
        if not confirm:
            _, comparison = await self.service.busy(self.service.compare(number))
            chosen = [item for item in comparison.items if item.selected]
            things = sum(item.type != HOLDERS for item in chosen)
            given = sum(len(item.members) for item in chosen if item.type == HOLDERS)
            if not things:
                raise BackupError("Nothing that can be brought back was deleted since then.")
            await reply(interaction, f"This creates {many(things, 'deleted thing')} again (channels and roles), and "
                        f"gives roles back {many(given, 'time')}. Nothing is deleted, and old messages do "
                        "not come back. Staff roles are not given to anybody. Run it again with `confirm` set to True "
                        "to go ahead, or choose what to restore on the dashboard.")
            return
        steps = await self.service.busy(self.service.restore(number, None, str(interaction.user)))
        await reply(interaction, f"✅ Started, with {many(steps, 'step')}. `/backup list` shows how far it is.")

    @backup.command(name="stop", description="Stop a running restore. What it has done so far stays")
    async def stop(self, interaction: discord.Interaction):
        await begin(interaction)
        self.service.cancel()
        await reply(interaction, "✅ It stops after the current step.")
