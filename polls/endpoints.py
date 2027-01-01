"""What the dashboard page may call, at /api/plugin/polls/..."""

import functools
import json

from aiohttp import web

from .errors import PollError
from .service import PollService
from .settings_form import SettingsError, SettingsForm
from .when import zone

MAX_BODY = 64 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise PollError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise PollError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise PollError("The request must be a JSON object.")
    return body


def _number(value, name: str) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > 15:
        raise PollError(f"'{name}' must be a number, written as text.")
    return int(value)


class Endpoints:
    def __init__(self, service: PollService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/options", self.options),
            ("GET", "/results", self.results),
            ("GET", "/people", self.people),
            ("POST", "/polls/create", self.create),
            ("POST", "/polls/save", self.save),
            ("POST", "/polls/post", self.post),
            ("POST", "/polls/end", self.end),
            ("POST", "/polls/cancel", self.cancel),
            ("POST", "/polls/delete", self.delete),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    @staticmethod
    async def _id(request) -> int:
        return _number((await _read(request)).get("id"), "id")

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def options(self, request) -> dict:
        return await self.service.options()

    async def results(self, request) -> dict:
        return await self.service.results(_number(request.query.get("id"), "id"))

    async def people(self, request) -> dict:
        query = request.query
        return await self.service.people(_number(query.get("id"), "id"), _number(query.get("offset", "0"), "offset"))

    async def create(self, request) -> dict:
        body = await _read(request)
        return await self.service.create(body.get("poll"), body.get("starts_at"))

    async def save(self, request) -> dict:
        body = await _read(request)
        return await self.service.save(_number(body.get("id"), "id"), body.get("poll"), body.get("starts_at"))

    async def post(self, request) -> dict:
        return {"channel": await self.service.post_now(await self._id(request))}

    async def end(self, request) -> dict:
        return await self.service.end(await self._id(request))

    async def cancel(self, request) -> dict:
        return {"question": await self.service.cancel(await self._id(request))}

    async def delete(self, request) -> dict:
        return {"question": await self.service.delete(await self._id(request))}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        values = (await _read(request)).get("values")
        name = values.get("timezone") if isinstance(values, dict) else None
        if isinstance(name, str) and zone(name) is None:
            raise PollError("That time zone does not exist. Use a name such as Europe/Berlin.")
        await self.form.save(values)
        self.service.settings_changed()
        return await self.form.describe()


def register(plugin, service: PollService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (PollError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Polls page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Polls page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
