"""Refusing new work while the plugin stops, and waiting for what has started."""

import functools

from .errors import GameError


def operation(method):
    """Only for methods that commands, buttons and the page call. One that started may finish.

    Works on the service and on its parts, which count together.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        service = getattr(self, "service", self)
        if service.stopping:
            raise GameError("The games are restarting. Try again in a moment.", 503)
        service.running += 1
        service.idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            service.running -= 1
            if not service.running:
                service.idle.set()

    return wrapper
