"""What Auto Setup makes for Giveaways."""

from .auto_setup import ROLE, TEXT, WAIT, Piece, Recipe


class GiveawaysSetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel", "giveaways", "default_channel_id", topic="New giveaways are posted here.",
              intro=("🎁 Giveaways", "New giveaways are posted here. To take part, "
                     "enter with the button below it. The bot draws the winners.")),
        Piece("role", ROLE, "Role to notify", "Giveaways", "default_role_id", optional=True, notified=True),
        Piece("wait", WAIT, "Members need this role first", setting="need_role_id", gate=("who", "role"), must=True),
    )

    async def problems(self, guild):
        problem = self.service.hold_up(guild, await self.service.config())
        return [problem] if problem else []
