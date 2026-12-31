"""Finds out who made a change.

Discord announces a change and its audit log entry separately, in either order.
Entries only arrive when the bot has View Audit Log.
"""

import asyncio
import time
from collections import deque
from collections.abc import Callable, Collection

import discord


class AuditTrail:
    def __init__(self, patience: float = 3.0, memory: float = 10.0):
        self.patience = patience  # How long a change waits for its entry.
        self.memory = memory  # How long an entry waits for its change.
        self._entries: deque = deque(maxlen=200)
        self._waiting: list[tuple[Callable, asyncio.Future]] = []
        self._closed = False

    def add(self, entry: discord.AuditLogEntry):
        for accepts, future in self._waiting:
            if not future.done() and accepts(entry):
                future.set_result(entry)
                return
        self._entries.append((time.monotonic(), entry))

    async def find(
        self, actions: Collection[discord.AuditLogAction], target_id: int, matches: Callable = lambda entry: True
    ) -> discord.AuditLogEntry | None:
        """The entry for a change that just happened, or None. Every entry is used for one change only."""

        def accepts(entry) -> bool:
            return entry.action in actions and getattr(entry.target, "id", None) == target_id and matches(entry)

        oldest = time.monotonic() - self.memory
        for item in self._entries:
            if item[0] >= oldest and accepts(item[1]):
                self._entries.remove(item)
                return item[1]
        if self._closed:
            return None
        future = asyncio.get_running_loop().create_future()
        waiting = (accepts, future)
        self._waiting.append(waiting)
        try:
            return await asyncio.wait_for(future, self.patience)
        except TimeoutError:
            return None
        finally:
            self._waiting.remove(waiting)

    def close(self):
        """Stop waiting. Changes that are still looking for their entry go on without it."""
        self._closed = True
        for _, future in self._waiting:
            if not future.done():
                future.set_result(None)


def touches(*attributes: str) -> Callable:
    """Accept entries that changed at least one of these attributes."""
    wanted = set(attributes)
    return lambda entry: any(name in wanted for diff in (entry.before, entry.after) for name, _ in diff)


def moves_roles(added: set[int], removed: set[int]) -> Callable:
    """Accept entries that gave or took only roles from this change."""

    def matches(entry) -> bool:
        given = {role.id for role in getattr(entry.after, "roles", [])}
        taken = {role.id for role in getattr(entry.before, "roles", [])}
        return bool(given or taken) and given <= added and taken <= removed

    return matches
