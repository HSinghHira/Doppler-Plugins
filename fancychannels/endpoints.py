"""What the dashboard page may call, at /api/plugin/fancychannels/..."""

import functools
import json

from aiohttp import web

from .errors import ChannelError
from .service import ChannelService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 512 * 1024   # A plan names every channel of the server.
BY = "from the dashboard"


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise ChannelError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise ChannelError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise ChannelError("The request must be a JSON object.")
    return body


class Endpoints:
    def __init__(self, service: ChannelService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("POST", "/apply", self.apply),
            ("GET", "/progress", self.progress),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def apply(self, request) -> dict:
        return self.service.apply(await _read(request), BY)

    async def progress(self, request) -> dict:
        return self.service.job.describe()

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        return await self.form.describe()


def register(plugin, service: ChannelService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (ChannelError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Fancy Channels page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Fancy Channels page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
