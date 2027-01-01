"""What Auto Setup makes for Server Log."""

from .auto_setup import ROLE, STAFF, TEXT, Piece, Recipe


class ServerLogSetup(Recipe):
    pieces = (
        Piece("staff", ROLE, "Staff role that sees the log", "Staff", optional=True),
        Piece("log", TEXT, "Log channel", "server-log", "log_channel_id", STAFF, topic="What changes on the server.",
              intro=("📜 Server log", "Who joins and leaves, and which roles, names and channels change, appears here. "
                     "`/serverlog status` shows what is logged.")),
    )

    async def problems(self, guild):
        found = [self.service._channel_problem(guild, await self.settings.get("log_channel_id"))]
        if not guild.me.guild_permissions.view_audit_log:
            found.append("The bot needs View Audit Log to say who made a change.")
        return [problem for problem in found if problem]
