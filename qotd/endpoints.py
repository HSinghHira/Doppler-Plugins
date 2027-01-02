"""What the dashboard page may call, at /api/plugin/qotd/..."""

import functools
import json

import discord
from aiohttp import web

from .errors import QotdError
from .schedule import read_times, read_weekdays, read_zone
from .service import QotdService, read_milestones
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 512 * 1024      # A long list of questions.
DASHBOARD = "Dashboard"      # Doppler does not tell plugins who is signed in.


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise QotdError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise QotdError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise QotdError("The request must be a JSON object.")
    return body


def _number(value, name: str = "id", most: int = 18) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > most:
        raise QotdError(f"'{name}' must be a number, as text.")
    return int(value)


def _flag(body: dict, name: str) -> bool:
    if not isinstance(value := body.get(name, False), bool):
        raise QotdError(f"'{name}' must be true or false.")
    return value


class Form(SettingsForm):
    """Also offers forums for the questions, and checks what Doppler knows no kind of setting for."""

    CHECKS = {"times": read_times, "weekdays": read_weekdays, "timezone": read_zone, "milestones": read_milestones}

    def _usable(self, guild, setting):
        found = super()._usable(guild, setting)
        if guild is None or setting.key != "channel_id":
            return found
        return [(category.name if category else "", channel)
                for category, channels in guild.by_category() for channel in channels
                if isinstance(channel, (discord.TextChannel, discord.ForumChannel))]

    def _check(self, setting, value):
        value = super()._check(setting, value)
        if check := self.CHECKS.get(setting.key):
            check(value)
        return value


class Endpoints:
    def __init__(self, service: QotdService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/questions", self.questions),
            ("POST", "/questions", self.add),
            ("POST", "/questions/change", self.change),
            ("POST", "/questions/next", self.first),
            ("POST", "/questions/delete", self.delete),
            ("POST", "/questions/decide", self.decide),
            ("POST", "/questions/clear", self.clear),
            ("POST", "/questions/import", self.add_many),
            ("GET", "/questions/export", self.export),
            ("POST", "/library", self.library),
            ("POST", "/post", self.post),
            ("POST", "/skip", self.skip),
            ("POST", "/again", self.again),
            ("POST", "/pause", self.pause),
            ("POST", "/resume", self.resume),
            ("GET", "/members", self.members),
            ("POST", "/members/reset", self.reset),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def questions(self, request) -> dict:
        query = request.query
        return await self.service.questions(query.get("filter", "upcoming"), query.get("category", ""),
                                            query.get("search", ""), _number(query.get("skip", "0"), "skip"))

    async def add(self, request) -> dict:
        body = await _read(request)
        return self.service.describe(await self.service.add(
            body.get("text"), body.get("category", ""), body.get("answers", []), first=_flag(body, "first")))

    async def change(self, request) -> dict:
        body = await _read(request)
        return self.service.describe(await self.service.change(
            _number(body.get("id")), body.get("text"), body.get("category", ""), body.get("answers", [])))

    async def first(self, request) -> dict:
        await self.service.put_first(_number((await _read(request)).get("id")))
        return {}

    async def delete(self, request) -> dict:
        await self.service.delete(_number((await _read(request)).get("id")))
        return {}

    async def decide(self, request) -> dict:
        body = await _read(request)
        if "approve" not in body:
            raise QotdError("'approve' must be true or false.")
        await self.service.decide(_number(body.get("id")), _flag(body, "approve"), first=_flag(body, "first"),
                                  reason=body.get("reason", ""), who=DASHBOARD)
        return {}

    async def clear(self, request) -> dict:
        category = (await _read(request)).get("category")
        if not isinstance(category, str):
            raise QotdError("'category' must be text. Leave it empty for all.")
        await self.service.clear(category or None)
        return {}

    async def add_many(self, request) -> dict:
        body = await _read(request)
        return await self.service.add_many(body.get("text"), body.get("category", ""))

    async def export(self, request) -> dict:
        return {"text": await self.service.export()}

    async def library(self, request) -> dict:
        return {"added": await self.service.add_library((await _read(request)).get("categories") or [])}

    async def post(self, request) -> dict:
        return await self.service.ask()

    async def skip(self, request) -> dict:
        return {"text": (await self.service.skip())["text"]}

    async def again(self, request) -> dict:
        await self.service.start_again()
        return {}

    async def pause(self, request) -> dict:
        await self.service.pause((await _read(request)).get("days", 0))
        return {}

    async def resume(self, request) -> dict:
        return {"next_at": await self.service.resume()}

    async def members(self, request) -> dict:
        return {"members": await self._members(request.query.get("by", "streak")),
                "counting": await self.service.settings.get("streaks")}

    async def _members(self, by: str) -> list[dict]:
        # Without the ID, which the page does not need.
        return [{key: person[key] for key in ("name", "streak", "best", "answers")}
                for person in await self.service.top(by, 50)]

    async def reset(self, request) -> dict:
        await self.service.forget_answers()
        return {}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        self.service.wake()
        return await self.form.describe()


def register(plugin, service: QotdService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (QotdError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Question of the Day page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = Form(plugin, given=("role_1_id", "role_2_id", "role_3_id"))
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
