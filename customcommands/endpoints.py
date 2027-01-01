"""What the dashboard page may call, at /api/plugin/customcommands/..."""

import functools
import json

from aiohttp import web

from .errors import CommandError
from .service import CommandService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise CommandError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise CommandError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise CommandError("The request must be a JSON object.")
    return body


def _id(value, what: str) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > 19:
        raise CommandError(f"'{what}' must be a number in quotes.")
    return int(value)


class Endpoints:
    def __init__(self, service: CommandService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("POST", "/commands/save", self.save),
            ("POST", "/commands/delete", self.delete),
            ("POST", "/tools/turn", self.turn),
            ("POST", "/clears/stop", self.stop),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return self.service.overview()

    async def save(self, request) -> dict:
        body = await _read(request)
        command_id = _id(body["id"], "id") if body.get("id") is not None else None
        return await self.service.save(command_id, body.get("command"))

    async def delete(self, request) -> dict:
        return {"name": await self.service.delete(_id((await _read(request)).get("id"), "id"))}

    async def turn(self, request) -> dict:
        body = await _read(request)
        await self.service.turn(body.get("name"), body.get("on"))
        return self.service.overview()

    async def stop(self, request) -> dict:
        self.service.clearing.stop(_id((await _read(request)).get("channel_id"), "channel_id"))
        return self.service.overview()

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        return await self.form.describe()


def register(plugin, service: CommandService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (CommandError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Custom Commands page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Custom Commands page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
