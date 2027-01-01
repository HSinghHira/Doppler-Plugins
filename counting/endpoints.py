"""What the dashboard page may call, at /api/plugin/counting/..."""

import functools
import json

from aiohttp import web

from .errors import CountingError
from .service import CountingService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise CountingError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise CountingError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise CountingError("The request must be a JSON object.")
    return body


class Endpoints:
    def __init__(self, service: CountingService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("POST", "/set", self.set_next),
            ("POST", "/rules", self.post_rules),
            ("POST", "/forget", self.forget),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def set_next(self, request) -> dict:
        return await self.service.set_next((await _read(request)).get("next"))

    async def post_rules(self, request) -> dict:
        return {"channel": await self.service.post_rules()}

    async def forget(self, request) -> dict:
        await self.service.forget()
        return {}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        return await self.form.describe()


def register(plugin, service: CountingService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (CountingError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Counting page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Counting page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
