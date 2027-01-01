"""What the dashboard page may call, at /api/plugin/freegames/..."""

import asyncio
import base64
import functools
import json

from aiohttp import web

from .errors import GamesError
from .logos import picture
from .service import GamesService, zone
from .settings_form import SettingsError, SettingsForm
from .stores import STORES

MAX_BODY = 32 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise GamesError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise GamesError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise GamesError("The request must be a JSON object.")
    return body


class Endpoints:
    def __init__(self, service: GamesService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/logos", self.logos),
            ("POST", "/check", self.check),
            ("POST", "/stores", self.turn),
            ("POST", "/post", self.post),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def logos(self, request) -> dict:
        def read():
            return {store: f"data:image/png;base64,{base64.b64encode(picture(store)).decode()}" for store in STORES}

        return {"logos": await asyncio.to_thread(read)}

    async def check(self, request) -> dict:
        return await self.service.overview(force=True)

    async def turn(self, request) -> dict:
        body = await _read(request)
        await self.service.turn(body.get("store"), body.get("enabled"))
        return await self.service.overview()

    async def post(self, request) -> dict:
        return {"channel": await self.service.post()}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        values = (await _read(request)).get("values")
        name = values.get("timezone") if isinstance(values, dict) else None
        if isinstance(name, str) and zone(name) is None:
            raise GamesError("That time zone does not exist. Use a name such as Europe/Berlin.")
        await self.form.save(values)
        return await self.form.describe()


def register(plugin, service: GamesService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (GamesError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Free Games page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Free Games page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    # The page shows these as tiles with logos instead.
    form.fields = {key: field for key, field in form.fields.items() if not key.startswith("store_")}
    return True
