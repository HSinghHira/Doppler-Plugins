"""What the dashboard page may call, at /api/plugin/serverguard/..."""

import functools
import json
import re

from aiohttp import web

from .errors import GuardError
from .raid import MAX_SHOWN
from .service import GuardService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024
DASHBOARD = "Dashboard"      # Doppler does not tell plugins who is signed in.


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise GuardError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise GuardError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise GuardError("The request must be a JSON object.")
    return body


def _id(value, name: str) -> int:
    """A Discord ID or a number, as text, because JavaScript rounds large ones."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,18}|[1-8]\d{18}", value, re.ASCII):
        raise GuardError(f"'{name}' must be a number, as text.")
    return int(value)


class Endpoints:
    def __init__(self, service: GuardService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/incidents", self.incidents),
            ("POST", "/incidents/release", self.release),
            ("GET", "/accounts", self.accounts),
            ("POST", "/accounts/trust", self.trust),
            ("POST", "/notice", self.notice),
            ("GET", "/raid", self.raid),
            ("GET", "/raid/members", self.raid_members),
            ("POST", "/raid/start", self.raid_start),
            ("POST", "/raid/end", self.raid_end),
            ("POST", "/raid/restore", self.raid_restore),
            ("POST", "/raid/remove", self.raid_remove),
            ("POST", "/raid/unban", self.raid_unban),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def incidents(self, request) -> dict:
        return await self.service.incidents(request.query.get("kind", "all"),
                                            _id(request.query.get("before", "0"), "before"))

    async def release(self, request) -> dict:
        return await self.service.release(_id((await _read(request)).get("id"), "id"), DASHBOARD)

    async def accounts(self, request) -> dict:
        return await self.service.accounts()

    async def trust(self, request) -> dict:
        body = await _read(request)
        if not isinstance(trusted := body.get("trusted"), bool):
            raise GuardError("'trusted' must be true or false.")
        await self.service.trust(_id(body.get("id"), "id"), trusted)
        return await self.service.accounts()

    async def notice(self, request) -> dict:
        return {"channel": await self.service.place_notice()}

    async def raid(self, request) -> dict:
        return await self.service.raid.overview()

    async def raid_members(self, request) -> dict:
        return await self.service.raid.members(_id(request.query.get("id"), "id"))

    async def raid_start(self, request) -> dict:
        await self.service.raid.turn_on(DASHBOARD)
        return await self.service.raid.overview()

    async def raid_end(self, request) -> dict:
        result = await self.service.raid.end(DASHBOARD, _id((await _read(request)).get("id"), "id"))
        return {**await self.service.raid.overview(), **result}

    async def raid_restore(self, request) -> dict:
        await self.service.raid.restore_again(_id((await _read(request)).get("id"), "id"))
        return {}

    async def raid_remove(self, request) -> dict:
        body = await _read(request)
        if not isinstance(keep := body.get("keep", []), list) or len(keep) > MAX_SHOWN:
            raise GuardError("'keep' must be a list of IDs.")
        return {"count": await self.service.raid.remove(
            _id(body.get("id"), "id"), body.get("how"), _id(body.get("last"), "last"),
            [_id(user_id, "keep") for user_id in keep])}

    async def raid_unban(self, request) -> dict:
        return {"count": await self.service.raid.unban(_id((await _read(request)).get("id"), "id"))}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        """A new trap channel gets its warning right away."""
        values, problem = (await _read(request)).get("values"), ""
        await self.form.save(values)
        if "trap_channel_id" in values:
            try:
                await self.service.place_notice()
            except GuardError as error:
                problem = error.message
        return {**await self.form.describe(), "problem": problem}


def register(plugin, service: GuardService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (GuardError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Server Guard page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Server Guard page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
