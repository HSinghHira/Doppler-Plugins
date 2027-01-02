"""What the dashboard page may call, at /api/plugin/autoreact/..."""

import functools
import json

from aiohttp import web

from .errors import ReactError
from .rules import is_id
from .service import ReactService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise ReactError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise ReactError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise ReactError("The request must be a JSON object.")
    return body


def _rule_id(body: dict) -> str:
    if not isinstance(value := body.get("id"), str):
        raise ReactError("'id' must be a rule's ID.")
    return value


def _channel(body: dict) -> int:
    if not is_id(value := body.get("channel_id")):
        raise ReactError("Choose a channel.")
    return int(value)


class Endpoints:
    def __init__(self, service: ReactService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("POST", "/save", self.save),
            ("POST", "/turn", self.turn),
            ("POST", "/move", self.move),
            ("POST", "/delete", self.delete),
            ("POST", "/pause", self.pause),
            ("POST", "/resume", self.resume),
            ("POST", "/try", self.attempt),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def save(self, request) -> dict:
        body = await _read(request)
        rule = await self.service.save(None if body.get("id") is None else _rule_id(body), body.get("rule"))
        return {"id": rule["id"]}

    async def turn(self, request) -> dict:
        body = await _read(request)
        await self.service.turn(_rule_id(body), body.get("enabled"))
        return {}

    async def move(self, request) -> dict:
        body = await _read(request)
        await self.service.move(_rule_id(body), body.get("by"))
        return {}

    async def delete(self, request) -> dict:
        await self.service.delete(_rule_id(await _read(request)))
        return {}

    async def pause(self, request) -> dict:
        body = await _read(request)
        return {"until": await self.service.pause(_channel(body), body.get("hours", 0))}

    async def resume(self, request) -> dict:
        await self.service.resume(_channel(await _read(request)))
        return {}

    async def attempt(self, request) -> dict:
        body = await _read(request)
        return await self.service.attempt(body.get("channel_id"), body.get("text", ""), body.get("kinds", []),
                                          body.get("who", ""), body.get("reply", False))

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        return await self.form.describe()


def register(plugin, service: ReactService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (ReactError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Auto React page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Auto React page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
