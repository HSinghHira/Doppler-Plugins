"""What the dashboard page may call, at /api/plugin/starboard/..."""

import functools
import json

from aiohttp import web

from .emojis import read_emojis
from .errors import StarboardError
from .service import StarboardService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise StarboardError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise StarboardError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise StarboardError("The request must be a JSON object.")
    return body


def _id(body: dict) -> int:
    value = body.get("id")
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or not 0 < int(value[:20]) < 2**63:
        raise StarboardError("'id' must be a message's ID.")
    return int(value[:20])


class Endpoints:
    def __init__(self, service: StarboardService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/posts", self.posts),
            ("POST", "/add", self.add),
            ("POST", "/remove", self.remove),
            ("POST", "/allow", self.allow),
            ("POST", "/scan", self.scan),
            ("GET", "/channels", self.channels),
            ("PUT", "/channels", self.save_channels),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def posts(self, request) -> dict:
        return await self.service.posts(request.query.get("sort", "new"), request.query.get("offset", "0"))

    async def add(self, request) -> dict:
        return {"new": await self.service.add((await _read(request)).get("link"))}

    async def remove(self, request) -> dict:
        await self.service.remove(_id(await _read(request)))
        return {}

    async def allow(self, request) -> dict:
        await self.service.allow(_id(await _read(request)))
        return {}

    async def scan(self, request) -> dict:
        return await self.service.start_scan((await _read(request)).get("days"))

    async def channels(self, request) -> dict:
        return await self.service.channels()

    async def save_channels(self, request) -> dict:
        await self.service.set_ignored((await _read(request)).get("channels"))
        return await self.service.channels()

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        values = (await _read(request)).get("values")
        if isinstance(values, dict) and isinstance(values.get("emojis"), str):
            guild = self.service.guild
            # Saved the way Discord writes them, so that renaming an emoji changes nothing.
            values["emojis"] = " ".join(read_emojis(values["emojis"], guild.emojis if guild else ()))
        await self.form.save(values)
        return await self.form.describe()


def register(plugin, service: StarboardService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (StarboardError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Starboard page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Starboard page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
