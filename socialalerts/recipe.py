"""What Auto Setup makes for Social Alerts."""

from .auto_setup import ROLE, TEXT, Piece, Recipe


class AlertsSetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel", "social-alerts", "default_channel_id", topic="New videos, streams and posts.",
              intro=("📣 Social alerts", "New videos, streams and posts are announced here.")),
        Piece("role", ROLE, "Role to notify", "Social Alerts", "default_role_id", optional=True, notified=True),
    )

    async def finish(self, guild, using, done):
        if await self.service.store.all():
            return []
        return ["Add your first alert next, under Alerts. The channel and role are chosen for you."]
