"""What the dashboard page may call, at /api/plugin/birthdays/..."""

import functools
import json
import re

from aiohttp import web

from .errors import BirthdayError
from .service import BirthdayService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024
MAX_SEARCH = 100


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise BirthdayError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise BirthdayError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise BirthdayError("The request must be a JSON object.")
    return body


def _search(request) -> str:
    search = request.query.get("q", "").strip()
    if len(search) > MAX_SEARCH:
        raise BirthdayError("The search text is too long.")
    return search


def _member_id(body: dict) -> int:
    """IDs arrive as text, because they are too long for JavaScript's numbers."""
    value = body.get("member_id")
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) >= 2**63:
        raise BirthdayError("Choose a member.")
    return int(value)


class Endpoints:
    def __init__(self, service: BirthdayService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/members", self.members),
            ("POST", "/birthdays", self.save),
            ("POST", "/birthdays/remove", self.remove),
            ("POST", "/test", self.test),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        page = request.query.get("page", "1")
        if not (page.isascii() and page.isdecimal() and 1 <= len(page) <= 6 and int(page)):
            raise BirthdayError("The page must be a positive number.")
        return await self.service.overview(_search(request), int(page))

    async def members(self, request) -> dict:
        return {"members": self.service.find_members(_search(request))}

    async def save(self, request) -> dict:
        body = await _read(request)
        member = self.service.member(_member_id(body))
        saved = await self.service.set(member, body.get("day"), body.get("month"), body.get("year"), staff=True)
        return {"name": member.display_name, "date": saved["date"]}

    async def remove(self, request) -> dict:
        await self.service.remove(_member_id(await _read(request)))
        return {}

    async def test(self, request) -> dict:
        return {"channel": await self.service.test()}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        self.service.retry_soon()
        return await self.form.describe()


def register(plugin, service: BirthdayService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (BirthdayError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Birthdays page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Birthdays page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
