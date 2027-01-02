"""What the dashboard page may call, at /api/plugin/scheduled/..."""

import functools
import json

from aiohttp import web

from .errors import ScheduleError
from .service import ScheduleService
from .settings_form import SettingsError, SettingsForm
from .timing import zone

MAX_BODY = 64 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise ScheduleError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise ScheduleError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise ScheduleError("The request must be a JSON object.")
    return body


def _id(body: dict) -> int:
    value = body.get("id")
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > 15:
        raise ScheduleError("'id' must be the number of a message.")
    return int(value)


class Endpoints:
    def __init__(self, service: ScheduleService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/options", self.options),
            ("POST", "/preview", self.preview),
            ("POST", "/messages/save", self.save),
            ("POST", "/messages/turn", self.turn),
            ("POST", "/messages/skip", self.skip),
            ("POST", "/messages/post", self.post),
            ("POST", "/messages/delete", self.delete),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def options(self, request) -> dict:
        return await self.service.options()

    async def preview(self, request) -> dict:
        return await self.service.preview((await _read(request)).get("schedule"))

    async def save(self, request) -> dict:
        body = await _read(request)
        message_id = _id(body) if body.get("id") is not None else None
        return await self.service.save(message_id, body.get("message"), body.get("enabled", True))

    async def turn(self, request) -> dict:
        body = await _read(request)
        return await self.service.turn(_id(body), body.get("enabled"))

    async def skip(self, request) -> dict:
        return await self.service.skip(_id(await _read(request)))

    async def post(self, request) -> dict:
        return {"channel": await self.service.post(_id(await _read(request)))}

    async def delete(self, request) -> dict:
        return {"name": await self.service.delete(_id(await _read(request)))}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        values = (await _read(request)).get("values")
        name = values.get("timezone") if isinstance(values, dict) else None
        if isinstance(name, str) and zone(name) is None:
            raise ScheduleError("That time zone does not exist. Use a name such as Europe/Berlin.")
        await self.form.save(values)
        self.service.wake()
        return await self.form.describe()


def register(plugin, service: ScheduleService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (ScheduleError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Scheduled Messages page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Scheduled Messages page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
