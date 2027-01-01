"""What the dashboard page may call, at /api/plugin/events/..."""

import functools
import json

from aiohttp import web

from .errors import EventError
from .service import EventService
from .settings_form import SettingsError, SettingsForm
from .when import zone

MAX_BODY = 64 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise EventError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise EventError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise EventError("The request must be a JSON object.")
    return body


def _number(value, name: str, longest: int = 15) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > longest:
        raise EventError(f"'{name}' must be a number, written as text.")
    return int(value)


class Endpoints:
    def __init__(self, service: EventService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/options", self.options),
            ("GET", "/people", self.people),
            ("POST", "/events/create", self.create),
            ("POST", "/events/save", self.save),
            ("POST", "/events/cancel", self.cancel),
            ("POST", "/events/post-again", self.post_again),
            ("POST", "/events/remove", self.remove),
            ("POST", "/events/delete", self.delete),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def options(self, request) -> dict:
        return await self.service.options()

    async def people(self, request) -> dict:
        query = request.query
        return await self.service.people(_number(query.get("id"), "id"), _number(query.get("offset", "0"), "offset"))

    async def create(self, request) -> dict:
        body = await _read(request)
        return await self.service.create(body.get("event"), body.get("starts_at"))

    async def save(self, request) -> dict:
        body = await _read(request)
        return await self.service.save(_number(body.get("id"), "id"), body.get("event"), body.get("starts_at"))

    async def cancel(self, request) -> dict:
        body = await _read(request)
        skip = body.get("skip", False)
        if type(skip) is not bool:
            raise EventError("'skip' must be true or false.")
        return await self.service.cancel(_number(body.get("id"), "id"), skip=skip)

    async def post_again(self, request) -> dict:
        return {"channel": await self.service.post_again(_number((await _read(request)).get("id"), "id"))}

    async def remove(self, request) -> dict:
        body = await _read(request)
        return {"title": await self.service.remove(_number(body.get("member"), "member", 19),
                                                   _number(body.get("id"), "id"))}

    async def delete(self, request) -> dict:
        return {"title": await self.service.delete(_number((await _read(request)).get("id"), "id"))}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        values = (await _read(request)).get("values")
        name = values.get("timezone") if isinstance(values, dict) else None
        if isinstance(name, str) and zone(name) is None:
            raise EventError("That time zone does not exist. Use a name such as Europe/Berlin.")
        await self.form.save(values)
        self.service.settings_changed()
        return await self.form.describe()


def register(plugin, service: EventService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (EventError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Events page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Events page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
