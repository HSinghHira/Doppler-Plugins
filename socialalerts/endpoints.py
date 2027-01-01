"""What the dashboard page may call, at /api/plugin/socialalerts/..."""

import dataclasses
import functools
import json

from aiohttp import web

from .errors import AlertError
from .service import AlertService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 32 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise AlertError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise AlertError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise AlertError("The request must be a JSON object.")
    return body


def _id(body: dict) -> int:
    value = body.get("id")
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > 15:
        raise AlertError("'id' must be the number of an alert.")
    return int(value)


class Endpoints:
    def __init__(self, service: AlertService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/options", self.options),
            ("POST", "/alerts/save", self.save),
            ("POST", "/alerts/delete", self.delete),
            ("POST", "/alerts/test", self.test),
            ("GET", "/connections", self.connections),
            ("PUT", "/connections", self.connect),
            ("POST", "/connections/delete", self.disconnect),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def options(self, request) -> dict:
        return await self.service.options()

    async def save(self, request) -> dict:
        body = await _read(request)
        if body.get("id") is not None:
            return await self.service.update(_id(body), body.get("alert"))
        platform = body.get("platform")
        if not isinstance(platform, str) or not platform:
            raise AlertError("Choose one of the offered platforms.")
        return await self.service.add(body.get("link"), body.get("alert"), platform)

    async def delete(self, request) -> dict:
        return {"name": await self.service.delete(_id(await _read(request)))}

    async def test(self, request) -> dict:
        return {"message": await self.service.test(_id(await _read(request)))}

    async def connections(self, request) -> dict:
        return {"platforms": await self.service.connections()}

    async def connect(self, request) -> dict:
        body = await _read(request)
        warning = await self.service.connect(body.get("platform"), body.get("keys"))
        return {"platforms": await self.service.connections(), "warning": warning}

    async def disconnect(self, request) -> dict:
        await self.service.disconnect((await _read(request)).get("platform"))
        return {"platforms": await self.service.connections()}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        return await self.form.describe()


def _hide_keys(settings):
    """Keys are entered on the page, so take them out of Doppler's form, as settings_form.py does with the rest."""
    schema = getattr(settings, "_schema", None)
    if isinstance(schema, dict):
        for key, setting in schema.items():
            schema[key] = dataclasses.replace(setting, hidden=True)


def register(plugin, service: AlertService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (AlertError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Social Alerts page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Social Alerts page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    _hide_keys(plugin.settings)
    return True
