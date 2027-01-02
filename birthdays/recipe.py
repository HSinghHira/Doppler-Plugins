"""What Auto Setup makes for Birthdays."""

from .auto_setup import ROLE, TEXT, WAIT, WRITE, Piece, Recipe


class Birthdays(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel", "birthdays", "channel_id", WRITE, topic="Happy birthday!",
              uses=("commands",),
              intro=("🎂 Birthdays", "Enter yours with `/birthday set`, and the server hears about it on the day. "
                     "`/birthday next` shows whose come next.")),
        Piece("role", ROLE, "Role for the day", "Birthday", "role_id", optional=True, given=True),
        Piece("wait", WAIT, "Members need this role first", setting="need_role_id", gate=("who", "role"), must=True),
    )

    async def problems(self, guild):
        return await self.service.problems(guild, await self.service.config())
