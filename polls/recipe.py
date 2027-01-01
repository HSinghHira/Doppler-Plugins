"""What Auto Setup makes for Polls."""

from .auto_setup import POSTING, ROLE, TEXT, WAIT, Piece, Recipe


class PollsSetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel", "polls", "default_channel_id", topic="New polls are posted here.",
              needs=(*POSTING, "create_public_threads", "read_message_history"),
              intro=("🗳️ Polls", "New polls are posted here. Vote with the buttons below them, and press **My vote** "
                     "to see or take back yours. `/polls` shows all that are running.")),
        Piece("role", ROLE, "Role to notify", "Polls", "default_role_id", optional=True, notified=True),
        Piece("wait", WAIT, "Members need this role first", setting="need_role_id", gate=("who", "role"), must=True),
    )

    async def problems(self, guild):
        problem = self.service.hold_up(guild, await self.service.config())
        return [problem] if problem else []
