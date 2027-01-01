"""The games' logos, as emojis that belong to the bot and work in every channel."""

import asyncio

import discord

from .canvas import file
from .catalog import GAMES

PREFIX = "games_v1_"   # A new number makes the bot upload changed pictures.


class Logos:
    def __init__(self, bot, log):
        self.bot, self.log = bot, log
        self.ready: dict[str, str] = {}     # How to write each logo in a message. Empty until they are uploaded.

    async def prepare(self):
        """Upload what is missing. The games work without logos too, with normal emojis."""
        try:
            async with asyncio.timeout(90):
                present = {emoji.name: emoji for emoji in await self.bot.fetch_application_emojis()}
                for game in ("lobby", *GAMES):
                    emoji = present.get(PREFIX + game)
                    if emoji is None:
                        image = await asyncio.to_thread(file, f"logos/{game}")
                        emoji = await self.bot.create_application_emoji(name=PREFIX + game, image=image)
                    self.ready[game] = str(emoji)
        except (discord.DiscordException, OSError, TimeoutError) as error:
            self.log.warning("The games' logos could not be prepared (%s). Normal emojis are used.",
                             type(error).__name__)
