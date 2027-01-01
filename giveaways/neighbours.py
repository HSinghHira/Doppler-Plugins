"""Levels and invites, asked from the plugins that count them while they are running.

This only uses what those plugins offer to their own commands and pages. It
never opens their databases.
"""

import asyncio
import time

PLUGINS = {"levels": ("levels", "level", "Levels"), "invites": ("invites", "invites", "Invite Tracker")}
FRESH = 10         # Seconds. When a giveaway starts, many members press at once.
EVERYBODY = 10**9


class Neighbours:
    def __init__(self, bot, log):
        self.bot, self.log = bot, log
        self._known: dict[str, tuple[float, dict[int, int]]] = {}
        self._lock = asyncio.Lock()

    def _service(self, kind: str):
        entry = self.bot.plugins.loaded.get(PLUGINS[kind][0])
        return getattr(getattr(entry, "instance", None), "service", None)

    def running(self, kind: str) -> bool:
        return self._service(kind) is not None

    async def numbers(self, kind: str) -> dict[int, int] | None:
        """Every member's level or invites, without those who have none. None if the plugin cannot tell."""
        service, (_, key, name) = self._service(kind), PLUGINS[kind]
        if service is None:
            return None
        async with self._lock:
            at, known = self._known.get(kind, (-FRESH, {}))
            if time.monotonic() - at < FRESH:
                return known
            try:
                answer = await service.leaderboard(limit=EVERYBODY)
                known = {int(member["id"]): member[key] for member in answer["members"]}
            except Exception as error:
                # It may be restarting, or a version that works differently.
                self.log.warning("%s did not answer: %s", name, type(error).__name__)
                return None
            self._known[kind] = (time.monotonic(), known)
            return known
