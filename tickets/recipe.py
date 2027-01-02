"""What Auto Setup makes for Tickets."""

from .auto_setup import POSTING, ROLE, STAFF, TEXT, Piece, Recipe, delete_message, is_posted
from .rooms import TICKET_CHANNEL_PERMISSIONS


class TicketsSetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Ticket channel", "support", "ticket_channel_id", topic="Open a ticket to get help.",
              locked=True, uses=("threads",),
              needs=tuple(key for key, _ in TICKET_CHANNEL_PERMISSIONS)),
        Piece("staff", ROLE, "Support role", "Support", "support_role_id", notified=True),
        Piece("log", TEXT, "Log channel", "ticket-log", "log_channel_id", STAFF, optional=True,
              topic="Tickets that were opened and closed.",
              intro=("🎫 Ticket log", "Opened and closed tickets appear here.")),
        Piece("transcripts", TEXT, "Transcript channel", "ticket-transcripts", "transcript_channel_id", STAFF,
              optional=True, wanted=False, needs=(*POSTING, "attach_files"),
              topic="What was written in deleted tickets."),
    )

    async def _posted(self) -> bool:
        return await is_posted(self.service.guild, *await self.message())

    async def message(self):
        panels = [panel for panel in await self.service.store.panels() if panel["message_id"]]
        return (panels[0]["channel_id"], panels[0]["message_id"]) if panels else (0, 0)

    async def steps(self, using, names):
        if await self._posted():
            return []
        return [f"Post the panel with the button to open a ticket in {names['channel']}."]

    async def finish(self, guild, using, done):
        if not await self._posted():
            posted = await self.service.publish(guild.get_channel(using["channel"]))
            done["panel"] = [using["channel"], posted["message_id"]]
        return []

    async def undo(self, guild, done):
        if done.get("panel"):
            await delete_message(guild, *done["panel"])
            await self.service.forget_message(done["panel"][1])

    async def problems(self, guild):
        return [problem["text"] for problem in await self.service.problems()]
