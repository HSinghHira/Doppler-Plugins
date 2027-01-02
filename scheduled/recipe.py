"""What Auto Setup makes for Scheduled Messages."""

from .auto_setup import ROLE, TEXT, Piece, Recipe


class ScheduledSetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel", "announcements", "default_channel_id", topic="News about this server.",
              intro=("📢 Announcements", "News about this server is posted here.")),
        Piece("role", ROLE, "Role to notify", "Announcements", "default_role_id", optional=True, notified=True),
    )

    async def finish(self, guild, using, done):
        if await self.service.store.all():
            return []
        return ["Write your first message next, with + New message. The channel and role are chosen for you."]
