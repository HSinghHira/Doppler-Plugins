"""What Auto Setup makes for StatsBot."""

from .auto_setup import TEXT, WAIT, Piece, Recipe


class StatsBotSetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel for the report", "server-activity", "report_channel_id",
              topic="How active the server was.",
              needs=("view_channel", "send_messages", "embed_links", "attach_files"),
              intro=("📈 StatsBot", "A report about the last week appears here every Monday. `/stats server` shows how "
                     "active the server is, and `/stats member` shows your own numbers. `/stats privacy` takes your "
                     "name off them.")),
        Piece("wait", WAIT, "Members need this role to get activity roles", setting="need_role_id"),
    )

    async def values(self, using):
        new = using["channel"] != await self.settings.get("report_channel_id")
        return {"report": "weekly"} if new and await self.settings.get("report") == "off" else {}

    async def problems(self, guild):
        await self.service.refresh()
        return self.service.problems(guild)
