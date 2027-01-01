"""What Auto Setup makes for Moderation."""

from .auto_setup import ROLE, STAFF, TEXT, Piece, Recipe


class ModerationSetup(Recipe):
    pieces = (
        Piece("staff", ROLE, "Staff role that sees the logs", "Staff", optional=True),
        Piece("log", TEXT, "Log channel", "mod-log", "log_channel_id", STAFF, topic="What moderators and filters did.",
              intro=("🛡️ Moderation log", "Warnings, mutes, kicks, bans and what the filters removed appear here.")),
        Piece("messages", TEXT, "Log of edited and deleted messages", "message-log", "message_log_channel_id", STAFF,
              optional=True, wanted=False, topic="Edited and deleted messages.",
              intro=("📝 Message log", "Messages that members edit or delete appear here.")),
    )

    async def values(self, using):
        chosen = using["messages"]
        new = chosen and chosen != await self.settings.get("message_log_channel_id")
        return {"log_messages": True} if new else {}

    async def problems(self, guild):
        return self.plugin.checker.problems(guild, await self.plugin.moderation.config())
