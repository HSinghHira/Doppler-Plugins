"""What Auto Setup makes for Starboard."""

from .auto_setup import TEXT, Piece, Recipe


class StarboardSetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Highlights channel", "starboard", "channel_id", topic="The best messages.",
              intro=("⭐ Starboard", "React with ⭐ to the best messages. Those with enough stars are reposted here.")),
    )

    async def problems(self, guild):
        return self.service.problems(guild, await self.service.config())
