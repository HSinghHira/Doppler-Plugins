"""The stores' logos, as emojis that belong to the bot and work in every channel."""

import asyncio
from pathlib import Path

import discord

from .stores import STORES

FOLDER = Path(__file__).with_name("logos")
PREFIX = "freegames_v1_"   # A new number makes the bot upload changed pictures.


def picture(store: str) -> bytes:
    return (FOLDER / f"{store}.png").read_bytes()


class Logos:
    def __init__(self, bot, log):
        self.bot, self.log = bot, log
        self._lock = asyncio.Lock()

    async def get(self, stores) -> dict[str, str]:
        """How to write each logo in a message. Stores whose logo is not available are left out."""
        async with self._lock:
            try:
                async with asyncio.timeout(60):
                    return await self._get([store for store in STORES if store in stores])
            except (discord.DiscordException, OSError, TimeoutError) as error:
                # The message is still useful without logos.
                self.log.warning("The store logos could not be prepared (%s).", type(error).__name__)
                return {}

    async def _get(self, stores: list[str]) -> dict[str, str]:
        if not stores:
            return {}
        present = {emoji.name: emoji for emoji in await self.bot.fetch_application_emojis()}
        found = {}
        for store in stores:
            emoji = present.get(PREFIX + store)
            if emoji is None:
                image = await asyncio.to_thread(picture, store)
                emoji = await self.bot.create_application_emoji(name=PREFIX + store, image=image)
            found[store] = str(emoji)
        return found
