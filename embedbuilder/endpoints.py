"""What the dashboard page may call, at /api/plugin/embedbuilder/..."""

import base64
import binascii
import functools
import json

from aiohttp import web

from .errors import BuilderError
from .service import BuilderService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 512 * 1024
# A picture of 2 MB, written as text. Doppler refuses to read more than 1 MB at once, so this is read in pieces.
MAX_UPLOAD = 3 * 1024 * 1024


async def _read(request, limit: int = MAX_BODY) -> dict:
    raw = bytearray()
    async for piece in request.content.iter_chunked(64 * 1024):
        raw += piece
        if len(raw) > limit:
            raise BuilderError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise BuilderError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise BuilderError("The request must be a JSON object.")
    return body


def _number(values, key: str = "id", most: int = 15) -> int:
    value = values.get(key)
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > most:
        raise BuilderError(f"'{key}' must be a number, written as text.")
    return int(value)


class Endpoints:
    def __init__(self, service: BuilderService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/options", self.options),
            ("GET", "/message", self.message),
            ("GET", "/version", self.version),
            ("GET", "/export", self.export),
            ("GET", "/picture", self.picture),
            ("POST", "/pictures", self.upload),
            ("POST", "/import", self.read),
            ("POST", "/messages/save", self.save),
            ("POST", "/messages/delete", self.delete),
            ("POST", "/messages/post", self.post),
            ("POST", "/messages/update", self.update),
            ("POST", "/posts/delete", self.delete_post),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def options(self, request) -> dict:
        return await self.service.options()

    async def message(self, request) -> dict:
        return await self.service.message(_number(request.query))

    async def version(self, request) -> dict:
        return await self.service.version(_number(request.query), _number(request.query, "revision"))

    async def export(self, request) -> dict:
        return await self.service.export(_number(request.query))

    async def picture(self, request) -> dict:
        kind, data = await self.service.pictures.read(request.query.get("name", ""))
        return {"data": f"data:{kind};base64,{base64.b64encode(data).decode()}"}

    async def upload(self, request) -> dict:
        data = (await _read(request, MAX_UPLOAD)).get("data")
        try:
            content = base64.b64decode(data, validate=True) if isinstance(data, str) else b""
        except (ValueError, binascii.Error):
            content = b""
        if not content:
            raise BuilderError("The picture did not arrive completely.")
        return {"name": await self.service.pictures.add(content)}

    async def read(self, request) -> dict:
        return await self.service.read((await _read(request)).get("text"))

    async def save(self, request) -> dict:
        body = await _read(request)
        saved_id = _number(body) if body.get("id") is not None else None
        return await self.service.save(saved_id, body.get("revision"), body.get("message"), body.get("adopt"))

    async def delete(self, request) -> dict:
        body = await _read(request)
        return await self.service.delete(_number(body), body.get("posts"))

    async def post(self, request) -> dict:
        body = await _read(request)
        return await self.service.post(
            _number(body), _number(body, "channel_id", 19), silent=body.get("silent", False),
            publish=body.get("publish", False), pin=body.get("pin", False), title=body.get("title", ""),
            tags=body.get("tags", []))

    async def update(self, request) -> dict:
        return await self.service.update(_number(await _read(request)))

    async def delete_post(self, request) -> dict:
        return await self.service.remove_post(_number(await _read(request)))

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        return await self.form.describe()


def register(plugin, service: BuilderService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (BuilderError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Advanced Embeds page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Advanced Embeds page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
