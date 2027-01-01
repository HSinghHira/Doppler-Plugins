"""What Auto Setup makes for Counting Game."""

from .auto_setup import TEXT, WRITE, Piece, Recipe


class Counting(Recipe):
    pieces = (
        Piece("channel", TEXT, "Counting channel", "counting", "channel_id", WRITE, topic="Count up, in turns.",
              needs=("view_channel", "send_messages", "embed_links", "read_message_history", "add_reactions")),
    )

    async def _new(self, using) -> bool:
        return using["channel"] != await self.settings.get("channel_id")

    async def steps(self, using, names):
        return [f"Post the rules of the game in {names['channel']}."] if await self._new(using) else []

    async def values(self, using):
        self.fresh = await self._new(using)     # By the time of finish(), the setting is saved.
        return {}

    async def finish(self, guild, using, done):
        if self.fresh:
            await self.service.post_rules()
        return []

    async def problems(self, guild):
        return self.service.problems(guild, await self.service.config())
