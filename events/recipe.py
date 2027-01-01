"""What Auto Setup makes for Events."""

from .auto_setup import ROLE, TEXT, WAIT, Piece, Recipe


class EventsSetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel", "events", "default_channel_id", topic="New events are posted here.",
              intro=("📅 Events", "New events are posted here. To take part, "
                     "sign up with the button below it. `/events` shows all of them.")),
        Piece("role", ROLE, "Role to notify", "Events", "default_role_id", optional=True, notified=True),
        Piece("wait", WAIT, "Members need this role first", setting="need_role_id", gate=("who", "role"), must=True),
    )

    async def problems(self, guild):
        problem = self.service.hold_up(guild, await self.service.config())
        return [problem] if problem else []
