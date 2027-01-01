"""What the dashboard page may call, at /api/plugin/reminders/..."""

import functools
import json

from aiohttp import web

from .errors import ReminderError
from .service import ReminderService
from .settings_form import SettingsError, SettingsForm
from .when import zone

MAX_BODY = 64 * 1024
MAX_SEARCH = 100


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise ReminderError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise ReminderError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise ReminderError("The request must be a JSON object.")
    return body


def _id(body: dict) -> int:
    value = body.get("id")
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > 15:
        raise ReminderError("'id' must be the number of a reminder.")
    return int(value)


class Endpoints:
    def __init__(self, service: ReminderService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("POST", "/reminders/delete", self.delete),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        page, search = request.query.get("page", "1"), request.query.get("q", "").strip()
        if not (page.isascii() and page.isdecimal() and 1 <= len(page) <= 6 and int(page)):
            raise ReminderError("The page must be a positive number.")
        if len(search) > MAX_SEARCH:
            raise ReminderError("The search text is too long.")
        return await self.service.overview(search, int(page))

    async def delete(self, request) -> dict:
        await self.service.delete(_id(await _read(request)))
        return {}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        values = (await _read(request)).get("values")
        name = values.get("timezone") if isinstance(values, dict) else None
        if isinstance(name, str) and zone(name) is None:
            raise ReminderError("That time zone does not exist. Use a name such as Europe/Berlin.")
        await self.form.save(values)
        return await self.form.describe()


def register(plugin, service: ReminderService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (ReminderError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Reminders page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Reminders page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
