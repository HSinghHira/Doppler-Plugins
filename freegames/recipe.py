"""What Auto Setup makes for Free Games Alert."""

from .auto_setup import ROLE, TEXT, Piece, Recipe
from .errors import GamesError


class FreeGames(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel", "free-games", "channel_id", topic="Games that are free to keep, every day."),
        Piece("role", ROLE, "Role to notify", "Free Games", "role_id", optional=True, notified=True),
    )

    async def _new(self, using) -> bool:
        return using["channel"] != await self.settings.get("channel_id")

    async def steps(self, using, names):
        return [f"Post today's free games in {names['channel']}."] if await self._new(using) else []

    async def values(self, using):
        self.fresh = await self._new(using)     # By the time of finish(), the setting is saved.
        return {}

    async def finish(self, guild, using, done):
        if self.fresh:
            try:
                await self.service.post()
            except GamesError as error:
                # No games or a store that does not answer: the daily message tries again.
                return [f"Today's games were not posted. {error.message}"]
        return []

    async def problems(self, guild):
        return await self.service._trouble()
