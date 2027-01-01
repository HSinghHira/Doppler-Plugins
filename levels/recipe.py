"""What Auto Setup makes for Levels."""

from .auto_setup import TEXT, WAIT, Piece, Recipe


class LevelsSetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Level-up channel", "level-ups", "announce_channel_id", topic="Who reached a new level.",
              needs=("view_channel", "send_messages", "embed_links", "attach_files"),
              intro=("🏆 Levels", "You earn XP by chatting, and new levels are announced here. `/rank` shows yours, "
                     "and `/levels` the leaderboard.")),
        Piece("wait", WAIT, "Members need this role first", setting="need_role_id", gate=("who", "role"), must=True),
    )

    async def values(self, using):
        new = using["channel"] != await self.settings.get("announce_channel_id")
        return {"announce": "channel"} if new else {}

    async def problems(self, guild):
        return self.service.problems(guild, await self.settings.all())
