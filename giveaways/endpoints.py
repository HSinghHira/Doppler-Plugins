"""What the dashboard page may call, at /api/plugin/giveaways/..."""

import functools
import json

from aiohttp import web

from .errors import GiveawayError
from .messages import MAX_MESSAGE
from .service import GiveawayService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise GiveawayError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise GiveawayError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise GiveawayError("The request must be a JSON object.")
    return body


def _number(value, name: str, longest: int = 15) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > longest:
        raise GiveawayError(f"'{name}' must be a number, written as text.")
    return int(value)


class Endpoints:
    def __init__(self, service: GiveawayService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/options", self.options),
            ("GET", "/entries", self.entries),
            ("POST", "/giveaways/start", self.start),
            ("POST", "/giveaways/save", self.save),
            ("POST", "/giveaways/end", self.end),
            ("POST", "/giveaways/reroll", self.reroll),
            ("POST", "/giveaways/cancel", self.cancel),
            ("POST", "/giveaways/post-again", self.post_again),
            ("POST", "/giveaways/delete", self.delete),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def options(self, request) -> dict:
        return await self.service.options()

    async def entries(self, request) -> dict:
        query = request.query
        return await self.service.entrants(_number(query.get("id"), "id"), _number(query.get("offset", "0"), "offset"))

    async def start(self, request) -> dict:
        body = await _read(request)
        return await self.service.start_new(body.get("giveaway"), body.get("ends_at"))

    async def save(self, request) -> dict:
        body = await _read(request)
        return await self.service.save(_number(body.get("id"), "id"), body.get("giveaway"), body.get("ends_at"))

    async def end(self, request) -> dict:
        return await self.service.end(_number((await _read(request)).get("id"), "id"))

    async def reroll(self, request) -> dict:
        body = await _read(request)
        winner = body.get("winner")
        return await self.service.reroll(
            _number(body.get("id"), "id"), None if winner is None else _number(winner, "winner", 19))

    async def cancel(self, request) -> dict:
        return {"prize": await self.service.cancel(_number((await _read(request)).get("id"), "id"))}

    async def post_again(self, request) -> dict:
        return {"channel": await self.service.post_again(_number((await _read(request)).get("id"), "id"))}

    async def delete(self, request) -> dict:
        return {"prize": await self.service.delete(_number((await _read(request)).get("id"), "id"))}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        values = (await _read(request)).get("values")
        text = values.get("win_message") if isinstance(values, dict) else None
        if isinstance(text, str) and len(text) > MAX_MESSAGE:
            raise GiveawayError(f"The message to the winners can have at most {MAX_MESSAGE} characters.")
        await self.form.save(values)
        self.service.settings_changed()
        return await self.form.describe()


def register(plugin, service: GiveawayService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (GiveawayError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Giveaways page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Giveaways page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
