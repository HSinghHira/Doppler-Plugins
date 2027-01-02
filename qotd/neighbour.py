"""Asks the Moderation plugin what its filters say about a text that the bot would post for a member.

Otherwise members could have the bot write what they may not write themselves.
This only calls a method of the running plugin, and never opens its database.
"""

import asyncio

PLUGIN = "automod"
TIMEOUT = 10


async def objects(bot, text: str, log) -> bool:
    """Whether a filter would stop the text. Without an answer, it counts as stopped."""
    entry = bot.plugins.loaded.get(PLUGIN)
    checker = getattr(getattr(entry, "instance", None), "checker", None)
    if checker is None or not hasattr(checker, "find"):
        return False
    try:
        return bool(await asyncio.wait_for(checker.find(text), TIMEOUT))
    except Exception as error:
        log.warning("Moderation did not say whether its filters allow a text: %s", type(error).__name__)
        return True
