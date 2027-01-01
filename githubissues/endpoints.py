"""What the dashboard page may call, at /api/plugin/githubissues/..."""

import dataclasses
import functools
import json

from aiohttp import web

from .errors import IssueError
from .service import IssueService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024
DASHBOARD = "Dashboard"      # Doppler does not tell plugins who is signed in.


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise IssueError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise IssueError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise IssueError("The request must be a JSON object.")
    return body


def _number(value, most: int = 18) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > most:
        raise IssueError("'id' must be a number, as text.")
    return int(value)


def _channel(body: dict) -> int:
    value = body.get("channel_id")
    if not value:
        raise IssueError("Choose a channel.")
    return _number(value, 20)


class Endpoints:
    def __init__(self, service: IssueService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/reports", self.reports),
            ("POST", "/reports/accept", self.accept),
            ("POST", "/reports/reject", self.reject),
            ("POST", "/reports/retry", self.retry),
            ("POST", "/reports/delete", self.delete),
            ("GET", "/labels", self.labels),
            ("POST", "/kinds/save", self.save_kind),
            ("POST", "/kinds/delete", self.delete_kind),
            ("POST", "/panel", self.publish),
            ("POST", "/panel/delete", self.remove_panel),
            ("PUT", "/connection", self.connect),
            ("POST", "/connection/delete", self.disconnect),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def reports(self, request) -> dict:
        before = request.query.get("before")
        return await self.service.reports(request.query.get("filter", "all"), _number(before) if before else 2**62)

    async def accept(self, request) -> dict:
        report = await self.service.accept(_number((await _read(request)).get("id")), DASHBOARD)
        return {"status": report["status"], "number": report["number"], "problem": report["problem"]}

    async def reject(self, request) -> dict:
        body = await _read(request)
        await self.service.reject(_number(body.get("id")), DASHBOARD, body.get("reason", ""))
        return {}

    async def retry(self, request) -> dict:
        report = await self.service.try_again(_number((await _read(request)).get("id")))
        return {"status": report["status"], "number": report["number"], "problem": report["problem"]}

    async def delete(self, request) -> dict:
        await self.service.delete(_number((await _read(request)).get("id")))
        return {}

    async def labels(self, request) -> dict:
        return await self.service.labels(request.query.get("repository", ""))

    async def save_kind(self, request) -> dict:
        body = await _read(request)
        kind_id = None if body.get("id") is None else _number(body["id"])
        return await self.service.save_kind(kind_id, body.get("kind"))

    async def delete_kind(self, request) -> dict:
        await self.service.delete_kind(_number((await _read(request)).get("id")))
        return {}

    async def publish(self, request) -> dict:
        body = await _read(request)
        return {"channel": await self.service.publish(
            _channel(body), body.get("title", ""), body.get("text", ""), body.get("style"), body.get("button"))}

    async def remove_panel(self, request) -> dict:
        await self.service.remove_panel()
        return {}

    async def connect(self, request) -> dict:
        body = await _read(request)
        return {"warning": await self.service.connect(body.get("token"), body.get("repository"))}

    async def disconnect(self, request) -> dict:
        await self.service.disconnect()
        return {}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        return await self.form.describe()


def _hide_connection(settings):
    """The page has its own place for these, so take them out of Doppler's form, as settings_form.py does."""
    schema = getattr(settings, "_schema", None)
    if isinstance(schema, dict):
        for key in ("github_token", "repository"):
            schema[key] = dataclasses.replace(schema[key], hidden=True)


def register(plugin, service: IssueService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (IssueError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the GitHub Issues page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    form.fields.pop("repository")       # Saved together with the token, after trying both.
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The GitHub Issues page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    _hide_connection(plugin.settings)
    return True
