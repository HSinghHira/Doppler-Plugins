"""What Auto Setup makes for GitHub Issues Writer."""

from .auto_setup import ROLE, STAFF, TEXT, WAIT, Piece, Recipe, is_posted


class IssuesSetup(Recipe):
    pieces = (
        Piece("panel", TEXT, "Channel to report in", "report-a-bug", topic="Report bugs and ideas with the button.",
              locked=True),
        Piece("review", TEXT, "Channel for reports to check", "report-review", "review_channel_id", STAFF,
              topic="New reports, for staff only.",
              intro=("🐙 Reports to check", "New reports appear here. Approve them to send them to GitHub.")),
        Piece("staff", ROLE, "Staff role", "Staff", "staff_role_id", notified=True),
        Piece("log", TEXT, "Channel that lists the issues", "issues", "log_channel_id", optional=True, wanted=False,
              topic="Issues that were created from Discord."),
        Piece("wait", WAIT, "Who can report", setting="reporter_role_id"),
    )

    async def current(self, piece):
        return (await self.service.panel())["channel_id"] if piece.key == "panel" else 0

    async def steps(self, using, names):
        return [] if await self._posted(using["panel"]) else [f"Post the button to report in {names['panel']}."]

    async def message(self):
        panel = await self.service.panel()
        return panel["channel_id"], panel["message_id"]

    async def _posted(self, channel_id: int) -> bool:
        """Whether the panel is in this channel already."""
        channel, message = await self.message()
        return channel == channel_id and await is_posted(self.service.guild, channel, message)

    async def finish(self, guild, using, done):
        if not await self._posted(using["panel"]):
            await self.service.publish(using["panel"])
            done["panel"] = (await self.service.panel())["message_id"]
        return [] if await self.service.token() and await self.service.main_repository() else [
            "Connect GitHub next, under Connection. Until then, nothing reaches it."]

    async def undo(self, guild, done):
        if done.get("panel") and (await self.service.panel())["message_id"] == done["panel"]:
            await self.service.remove_panel()

    async def problems(self, guild):
        return await self.service.notices()
