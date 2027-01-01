"""What the dashboard page may call, at /api/plugin/applications/..."""

import functools
import json

from aiohttp import web

from .errors import ApplicationError
from .service import ApplicationService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 128 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise ApplicationError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise ApplicationError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise ApplicationError("The request must be a JSON object.")
    return body


def _number(value, most: int = 18) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > most:
        raise ApplicationError("'id' must be a number, as text.")
    return int(value)


class Endpoints:
    def __init__(self, service: ApplicationService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/applications", self.applications),
            ("POST", "/applications/accept", self.accept),
            ("POST", "/applications/reject", self.reject),
            ("POST", "/applications/delete", self.delete),
            ("POST", "/positions/save", self.save_position),
            ("POST", "/positions/delete", self.delete_position),
            ("POST", "/panel", self.publish),
            ("POST", "/panel/delete", self.remove_panel),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def applications(self, request) -> dict:
        before = request.query.get("before")
        return await self.service.applications(request.query.get("filter", "all"),
                                               _number(before) if before else 2**62)

    async def accept(self, request) -> dict:
        body = await _read(request)
        return {"warning": await self.service.accept(_number(body.get("id")), note=body.get("note", ""))}

    async def reject(self, request) -> dict:
        body = await _read(request)
        return {"warning": await self.service.reject(_number(body.get("id")), note=body.get("note", ""))}

    async def delete(self, request) -> dict:
        await self.service.delete(_number((await _read(request)).get("id")))
        return {}

    async def save_position(self, request) -> dict:
        body = await _read(request)
        position_id = None if body.get("id") is None else _number(body["id"])
        return await self.service.save_position(position_id, body.get("position"))

    async def delete_position(self, request) -> dict:
        await self.service.delete_position(_number((await _read(request)).get("id")))
        return {}

    async def publish(self, request) -> dict:
        body = await _read(request)
        if not body.get("channel_id"):
            raise ApplicationError("Choose a channel.")
        return {"channel": await self.service.publish(
            _number(body["channel_id"], 20), body.get("title", ""), body.get("text", ""))}

    async def remove_panel(self, request) -> dict:
        await self.service.remove_panel()
        return {}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        self.service.hurry()
        return await self.form.describe()


def register(plugin, service: ApplicationService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (ApplicationError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Applications page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Applications page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
