"""What Auto Setup makes for Suggestions."""

from .auto_setup import POSTING, ROLE, STAFF, TEXT, WAIT, Piece, Recipe, is_posted


class SuggestionsSetup(Recipe):
    pieces = (
        Piece("panel", TEXT, "Channel for ideas", "suggestions", "channel_id", topic="Send ideas and vote on them.",
              needs=(*POSTING, "create_public_threads"), locked=True, uses=("threads",)),
        Piece("staff", ROLE, "Staff role", "Staff", "staff_role_id", notified=True),
        Piece("review", TEXT, "Channel for ideas to check first", "idea-review", "review_channel_id", STAFF,
              optional=True, wanted=False, topic="New ideas, for staff only."),
        Piece("wait", WAIT, "Who can send ideas", setting="author_role_id"),
    )

    async def current(self, piece):
        return (await self.service.panel())["channel_id"] if piece.key == "panel" else 0

    async def values(self, using):
        new = using["review"] and using["review"] != await self.settings.get("review_channel_id")
        return {"check_first": True} if new else {}

    async def steps(self, using, names):
        return [] if await self._posted(using["panel"]) else [f"Post the button to send ideas in {names['panel']}."]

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
        return []

    async def undo(self, guild, done):
        if done.get("panel") and (await self.service.panel())["message_id"] == done["panel"]:
            await self.service.remove_panel()

    async def problems(self, guild):
        return await self.service.notices(await self.service.github_state())
