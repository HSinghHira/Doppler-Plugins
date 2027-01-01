"""Which slash commands exist, and telling Discord about them.

Doppler only tells Discord after plugins start or stop, but these commands also change in between.
They are added later than other plugins' commands, because a plugin whose command name is taken
does not start. Everything that is added here is also in the cog's own list, so discord.py removes
it together with the cog.
"""

import asyncio

import discord
from discord import app_commands

from .spec import shape

SETTLE = 1.5         # Several quick changes become one request.
MAX_TOTAL = 95       # Discord allows 100 commands. The rest is for other plugins.


class Registry:
    def __init__(self, bot, log):
        self.bot, self.log = bot, log
        self.cog = self.build = None        # Set by the service once the cog exists.
        self.opened = False
        self.taken: set[str] = set()        # Names that another plugin has.
        self.full: set[str] = set()         # Commands for which there was no room.
        self.problem = ""
        self._custom: dict[int, tuple[tuple, app_commands.Command]] = {}
        self._mine: dict[str, app_commands.Command] = {}
        self._wanted = asyncio.Event()
        self._task: asyncio.Task | None = None

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="customcommands-sync")

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    # --------------------------------------------------------------- commands

    def apply(self, tools: dict[str, app_commands.Command], commands: list[dict]) -> bool:
        """Make exactly these commands exist. Returns whether Discord has to know."""
        self.opened = True
        wanted = dict(tools)
        for command in commands:
            known = self._custom.get(command["id"])
            if known is None or known[0] != shape(command["spec"]):
                known = (shape(command["spec"]), self.build(command))
                self._custom[command["id"]] = known
            wanted[command["spec"]["name"]] = known[1]
        ids = {command["id"] for command in commands}
        self._custom = {key: value for key, value in self._custom.items() if key in ids}

        changed = False
        for name, command in list(self._mine.items()):
            if wanted.get(name) is not command:
                self.bot.tree.remove_command(name)
                self.cog.__cog_app_commands__.remove(command)
                del self._mine[name]
                changed = True
        self.taken, self.full = set(), set()
        for name, command in wanted.items():
            if name in self._mine:
                continue
            if self.bot.tree.get_command(name) is not None:
                self.taken.add(name)
            elif len(self.bot.tree.get_commands(type=discord.AppCommandType.chat_input)) >= MAX_TOTAL:
                self.full.add(name)
            else:
                self.bot.tree.add_command(command)
                self.cog.__cog_app_commands__.append(command)
                self._mine[name] = command
                changed = True
        return changed

    def trouble(self, name: str) -> str | None:
        if name in self.taken:
            return f"Another plugin has a command called /{name}, so this one is not there."
        if name in self.full:
            return "Your server has too many commands, so this one is not there. Discord allows 100."
        return None

    # ---------------------------------------------------------------- Discord

    def tell_discord(self):
        self._wanted.set()

    async def _run(self):
        await self.bot.wait_until_ready()
        while True:
            await self._wanted.wait()
            await asyncio.sleep(SETTLE)
            self._wanted.clear()
            try:
                await self._sync()
                self.problem = ""
            except (discord.HTTPException, app_commands.AppCommandError, OSError, TimeoutError) as error:
                self.log.warning("Discord did not take the commands: %s", error)
                self.problem = "Discord did not take the last change to the commands. Save a command again to retry, " \
                               "or press Reload on this plugin under Plugins."
            except Exception:
                self.log.exception("Telling Discord about the commands failed.")
                self.problem = "Something went wrong while telling Discord about the commands. The details are in " \
                               "the bot's log."

    async def _sync(self):
        """The same as Doppler does after a plugin starts, so that the two never disagree."""
        if not self.bot.guilds:
            return
        guild, tree = self.bot.guilds[0], self.bot.tree
        tree.clear_commands(guild=guild)
        tree.copy_global_to(guild=guild)
        await tree.sync(guild=guild)
