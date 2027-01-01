"""What Auto Setup makes for Auto Role."""

from .auto_setup import ROLE, WAIT, Piece, Recipe


class AutoRoleSetup(Recipe):
    place = False
    pieces = (
        Piece("member", ROLE, "Role for new members", "Member", "role_1_id", given=True),
        Piece("bots", ROLE, "Role for new bots", "Bots", "bot_role_id", optional=True, given=True),
        Piece("wait", WAIT, "Role to wait for", setting="wait_role_id", gate=("give_when", "role"), must=True),
    )

    async def problems(self, guild):
        return self.service._problems(guild, await self.service.config())
