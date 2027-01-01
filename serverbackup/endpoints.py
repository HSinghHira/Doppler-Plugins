"""What the dashboard page may call, at /api/plugin/serverbackup/..."""

import functools
import json

from aiohttp import web

from .errors import BackupError
from .service import BackupService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 256 * 1024   # A restore names everything it brings back.
BY = "the dashboard"


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise BackupError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise BackupError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise BackupError("The request must be a JSON object.")
    return body


def _id(value) -> int:
    # bool is a kind of int in Python, and SQLite integers stop at 64 bits.
    if type(value) is not int or not 0 < value < 2**63:
        raise BackupError("'id' must be the number of a backup.")
    return value


class Endpoints:
    def __init__(self, service: BackupService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/compare", self.compare),
            ("POST", "/create", self.create),
            ("POST", "/edit", self.edit),
            ("POST", "/delete", self.delete),
            ("POST", "/restore", self.restore),
            ("POST", "/stop", self.stop),
            ("POST", "/repoint", self.repoint),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def compare(self, request) -> dict:
        text = request.query.get("id", "")
        return await self.service.plan(_id(int(text) if text.isascii() and text.isdigit() and len(text) < 19 else 0))

    async def create(self, request) -> dict:
        return await self.service.create((await _read(request)).get("name", ""))

    async def edit(self, request) -> dict:
        body = await _read(request)
        return await self.service.edit(_id(body.get("id")), body.get("name"), body.get("kept"))

    async def delete(self, request) -> dict:
        await self.service.delete(_id((await _read(request)).get("id")))
        return {}

    async def restore(self, request) -> dict:
        body = await _read(request)
        keys, settings = body.get("items"), body.get("settings", True)
        if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
            raise BackupError("'items' must be a list of texts.")
        if not isinstance(settings, bool):
            raise BackupError("'settings' must be true or false.")
        return {"steps": await self.service.restore(_id(body.get("id")), keys, BY, settings=settings)}

    async def stop(self, request) -> dict:
        self.service.cancel()
        return {}

    async def repoint(self, request) -> dict:
        return {"changed": await self.service.repoint()}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        self.service.settings_changed()
        return await self.form.describe()


def register(plugin, service: BackupService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (BackupError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Server Backup page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Server Backup page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
