"""What Auto Setup makes for Games."""

from .auto_setup import POSTING, TEXT, WRITE, Piece, Recipe, is_posted


class GamesSetup(Recipe):
    pieces = (
        Piece("lobby", TEXT, "Channel for games", "games", "lobby_channel_id", WRITE, topic="Pick a game and have fun.",
              needs=(*POSTING, "attach_files")),
        Piece("wins", TEXT, "Channel for large wins", "big-wins", "wins_channel_id", optional=True, wanted=False,
              topic="The largest wins on this server."),
        Piece("lottery", TEXT, "Channel for lottery results", "lottery", "lottery_channel_id", optional=True,
              wanted=False, topic="Who won the lottery.", needs=(*POSTING, "attach_files")),
    )

    async def message(self):
        config = await self.service.config()
        return config.lobby_channel_id, config.lobby_message_id

    async def _posted(self, channel_id: int) -> bool:
        channel, message = await self.message()
        return channel == channel_id and await is_posted(self.service.guild, channel, message)

    async def steps(self, using, names):
        self.posted = await self._posted(using["lobby"])
        return [] if self.posted else [f"Post the lobby, where members pick a game, in {names['lobby']}."]

    async def values(self, using):
        # Asked before the setting changes, because afterwards the old message would seem to be in the new channel.
        self.posted = await self._posted(using["lobby"])
        return {}

    async def finish(self, guild, using, done):
        if not self.posted:
            await self.settings.set("lobby_message_id", 0)
            done["lobby"] = (await self.service.lobby.publish(using["lobby"]))["message_id"]
        return []

    async def undo(self, guild, done):
        if done.get("lobby") and (await self.message())[1] == done["lobby"]:
            await self.service.lobby.remove()

    async def problems(self, guild):
        return await self.service.problems()
