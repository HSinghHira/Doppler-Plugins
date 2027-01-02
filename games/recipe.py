"""What Auto Setup makes for Games."""

from .auto_setup import CATEGORY, POSTING, TEXT, WRITE, Piece, Recipe, is_posted


class GamesSetup(Recipe):
    pieces = (
        Piece("lobby", TEXT, "Channel for games", "games", "lobby_channel_id", topic="Pick a game and have fun.",
              uses=("commands",), locked=True,
              needs=(*POSTING, "attach_files")),
        Piece("rooms", CATEGORY, "Category for game rooms", "Game rooms", "room_category_id", optional=True,
              needs=("view_channel", "manage_channels")),
        Piece("wins", TEXT, "Channel for large wins", "big-wins", "wins_channel_id", optional=True, wanted=False,
              topic="The largest wins on this server."),
        Piece("lottery", TEXT, "Channel for lottery results", "lottery", "lottery_channel_id", optional=True,
              wanted=False, topic="Who won the lottery.", needs=(*POSTING, "attach_files")),
        Piece("counting", TEXT, "Counting channel", "counting", "counting_channel_id", WRITE, optional=True,
              wanted=False, topic="Count up, in turns.",
              needs=(*POSTING, "attach_files", "read_message_history", "add_reactions")),
    )

    async def wanted(self):
        """Without bets, nobody wins coins, so there would be nothing to tell."""
        config = await self.service.config()
        left_out = {key for key, needed in (("wins", config.gambling), ("rooms", config.rooms)) if not needed}
        return tuple(piece for piece in self.pieces if piece.key not in left_out)

    async def message(self):
        config = await self.service.config()
        return config.lobby_channel_id, config.lobby_message_id

    async def _posted(self, channel_id: int) -> bool:
        channel, message = await self.message()
        return channel == channel_id and await is_posted(self.service.guild, channel, message)

    async def steps(self, using, names):
        self.posted = await self._posted(using["lobby"])
        found = [] if self.posted else [f"Post the lobby, where members pick a game, in {names['lobby']}."]
        if await self._new_counting(using):
            found.append(f"Turn on Counting, and post its banner with the rules in {names['counting']}.")
        return found

    async def _new_counting(self, using) -> bool:
        return bool(using.get("counting")) and using["counting"] != await self.settings.get("counting_channel_id")

    async def values(self, using):
        # Asked before the setting changes, because afterwards the old message would seem to be in the new channel.
        self.posted, self.count = await self._posted(using["lobby"]), await self._new_counting(using)
        return {"on_counting": True} if self.count else {}

    async def finish(self, guild, using, done):
        if not self.posted:
            await self.settings.set("lobby_message_id", 0)
            done["lobby"] = (await self.service.lobby.publish(using["lobby"]))["message_id"]
        if self.count:
            await self.service.counting.look()
            await self.service.lobby.refresh()
        return []

    async def undo(self, guild, done):
        if done.get("lobby") and (await self.message())[1] == done["lobby"]:
            await self.service.lobby.remove()

    async def problems(self, guild):
        return await self.service.problems()
