"""What the dashboard page may call, at /api/plugin/invites/..."""

import functools
import json

from aiohttp import web

from .errors import InviteTrackerError
from .service import FILTERS, MAX_INVITES, STAFF_PERMISSIONS, InviteService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 32 * 1024
MAX_SEARCH = 100
PER_PAGE = 25


async def _read(request) -> dict:
    raw = bytearray()
    async for piece in request.content.iter_chunked(MAX_BODY):
        raw += piece
        if len(raw) > MAX_BODY:
            raise InviteTrackerError("The request is too large.", 413)
    try:
        body = json.loads(bytes(raw))
    except (ValueError, RecursionError):
        raise InviteTrackerError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise InviteTrackerError("The request must be a JSON object.")
    return body


def _number(body: dict, key: str, low: int, high: int) -> int:
    value = body.get(key)
    if type(value) is not int or not low <= value <= high:  # bool is a kind of int in Python.
        raise InviteTrackerError(f"The {key} must be a whole number from {low:,} to {high:,}.")
    return value


def _id(value) -> int:
    if not isinstance(value, str) or not (value.isascii() and value.isdecimal()) or len(value) > 20 \
            or not 0 < int(value) < 2**63:
        raise InviteTrackerError("That is not a Discord ID.")
    return int(value)


def _offset(request) -> int:
    page = request.query.get("page", "1")
    if not (page.isascii() and page.isdecimal()) or len(page) > 7 or int(page) < 1:
        raise InviteTrackerError("That page does not exist.")
    return (int(page) - 1) * PER_PAGE


class Endpoints:
    def __init__(self, service: InviteService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/leaderboard", self.leaderboard),
            ("POST", "/bonus", self.bonus),
            ("POST", "/reset", self.reset),
            ("GET", "/joins", self.joins),
            ("POST", "/joins/void", self.void),
            ("GET", "/rewards", self.rewards),
            ("POST", "/rewards", self.add_reward),
            ("POST", "/rewards/delete", self.remove_reward),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def leaderboard(self, request) -> dict:
        search = request.query.get("q", "").strip()
        if len(search) > MAX_SEARCH:
            raise InviteTrackerError("The search text is too long.")
        found = await self.service.leaderboard(_offset(request), PER_PAGE, search)
        return {**found, "per_page": PER_PAGE, "max_bonus": MAX_INVITES}

    async def bonus(self, request) -> dict:
        body = await _read(request)
        number = _number(body, "bonus", -MAX_INVITES, MAX_INVITES)
        now = await self.service.change_bonus(self.service.member(_id(body.get("id"))), number, add=False)
        return {"invites": now["invites"]}

    async def reset(self, request) -> dict:
        if (await _read(request)).get("confirm") is not True:
            raise InviteTrackerError("This has to be confirmed.")
        await self.service.start_over()
        return {}

    async def joins(self, request) -> dict:
        show, inviter = request.query.get("show", "all"), request.query.get("inviter")
        if show not in FILTERS:
            raise InviteTrackerError("That choice does not exist.")
        found = await self.service.joins(_id(inviter) if inviter else 0, show, _offset(request), PER_PAGE)
        return {**found, "per_page": PER_PAGE}

    async def void(self, request) -> dict:
        body = await _read(request)
        if not isinstance(body.get("void"), bool):
            raise InviteTrackerError("Choose whether the invite counts.")
        await self.service.set_void(_id(body.get("id")), body["void"])
        return {}

    async def rewards(self, request) -> dict:
        guild, taken = self.service.guild, self.service.rewards
        config, rows, choices = await self.service.config(), [], []
        for role_id, invites in taken.items():
            role = guild.get_role(role_id) if guild else None
            rows.append({
                "id": str(role_id), "invites": invites, "name": role.name if role else f"Role {role_id}",
                "color": str(role.color) if role and role.color.value else None,
                "problem": self.service.role_problem(guild, role) if guild else None,
            })
        if guild:
            choices = [
                {"id": str(role.id), "name": role.name} for role in sorted(guild.roles, reverse=True)
                if not role.is_default() and not role.managed and role.id not in taken
                and role.id != config.need_role_id
                and not any(getattr(role.permissions, attribute) for attribute, _ in STAFF_PERMISSIONS)
            ]
        return {
            "connected": guild is not None, "rewards": rows, "roles": choices, "max_invites": MAX_INVITES,
            "stay_days": (await self.service.overview())["stay_days"],
        }

    async def add_reward(self, request) -> dict:
        body = await _read(request)
        invites, role_id, guild = _number(body, "invites", 1, MAX_INVITES), _id(body.get("id")), self.service.guild
        if guild is None:
            raise InviteTrackerError("The bot is still connecting to Discord. Try again in a moment.", 503)
        await self.service.set_reward(guild.get_role(role_id), invites)
        return await self.rewards(request)

    async def remove_reward(self, request) -> dict:
        await self.service.remove_reward(_id((await _read(request)).get("id")))
        return await self.rewards(request)

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        self.service.settings_changed()
        return {**await self.form.describe(), "problems": len((await self.service.overview())["problems"])}


def register(plugin, service: InviteService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (InviteTrackerError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Invites page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Invites page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
