"""What the dashboard page may call, at /api/plugin/serverstats/..."""

import functools
import json

from aiohttp import web

from .errors import StatsError
from .service import StatsService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024
BY = "from the dashboard"


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise StatsError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise StatsError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise StatsError("The request must be a JSON object.")
    return body


def _id(body: dict) -> int:
    value = body.get("id")
    # bool is a kind of int in Python, and SQLite integers stop at 64 bits.
    if type(value) is not int or not 0 < value < 2**63:
        raise StatsError("'id' must be the number of a counter.")
    return value


class Endpoints:
    def __init__(self, service: StatsService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("POST", "/setup", self.setup),
            ("POST", "/add", self.add),
            ("POST", "/edit", self.edit),
            ("POST", "/restore", self.restore),
            ("POST", "/delete", self.delete),
            ("POST", "/delete-all", self.delete_all),
            ("POST", "/update", self.update),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def setup(self, request) -> dict:
        return {"created": await self.service.setup((await _read(request)).get("preset"), BY)}

    async def add(self, request) -> dict:
        body = await _read(request)
        role = body.get("role_id")
        role_id = int(role) if isinstance(role, str) and role.isascii() and role.isdigit() and len(role) < 20 else 0
        return {"name": await self.service.add(body.get("kind"), role_id, body.get("template"), BY)}

    async def edit(self, request) -> dict:
        body = await _read(request)
        return {"message": await self.service.edit(_id(body), body.get("template"))}

    async def restore(self, request) -> dict:
        return {"name": await self.service.restore(_id(await _read(request)), BY)}

    async def delete(self, request) -> dict:
        await self.service.remove(_id(await _read(request)), BY)
        return {}

    async def delete_all(self, request) -> dict:
        return {"deleted": await self.service.remove_all(BY)}

    async def update(self, request) -> dict:
        self.service.update_soon()
        return {}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        if self.service.guild is not None:
            self.service.update_soon()
        return await self.form.describe()


def register(plugin, service: StatsService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (StatsError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Server Stats page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Server Stats page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
