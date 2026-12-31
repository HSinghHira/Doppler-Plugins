"""What the plugin's parts share: expected failures, and waiting for running work."""

import asyncio
import contextlib
import functools


class ModerationError(Exception):
    """An expected failure. The message is shown to whoever asked."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


class Stopping(ModerationError):
    def __init__(self):
        super().__init__("Moderation is restarting. Try again in a moment.", 503)


class Work:
    """Counts what is running, so that the plugin can finish it before Doppler closes the database."""

    def __init__(self):
        self.stopping = False
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()

    @contextlib.contextmanager
    def one(self):
        if self.stopping:
            raise Stopping
        self._running += 1
        self._idle.clear()
        try:
            yield
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    async def stop(self, seconds: float) -> bool:
        """Refuse new work and wait for what is running. Returns whether all of it finished."""
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), seconds)
        except TimeoutError:
            return False
        return True


def tracked(method):
    """For methods that events, commands and endpoints call. Its object needs a `work`."""

    @functools.wraps(method)
    async def wrapper(self, *args, **options):
        with self.work.one():
            return await method(self, *args, **options)

    return wrapper
