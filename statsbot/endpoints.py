"""What the dashboard page may call, at /api/plugin/statsbot/..."""

import functools
import json

import discord
from aiohttp import web

from .clock import PERIODS, iso, zone
from .errors import StatsBotError
from .figures import COUNTED, MEASURES
from .roles import KINDS, MAX_AMOUNT, MAX_DAYS, powers, role_problem
from .service import StatsService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 32 * 1024
MAX_SEARCH = 100
PER_PAGE = 25
QUIET_DAYS = (7, 14, 30, 60, 90)


async def _read(request) -> dict:
    raw = bytearray()
    async for piece in request.content.iter_chunked(MAX_BODY):
        raw += piece
        if len(raw) > MAX_BODY:
            raise StatsBotError("The request is too large.", 413)
    try:
        body = json.loads(bytes(raw))
    except (ValueError, RecursionError):
        raise StatsBotError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise StatsBotError("The request must be a JSON object.")
    return body


def _number(body: dict, key: str, low: int, high: int) -> int:
    value = body.get(key)
    if type(value) is not int or not low <= value <= high:  # bool is a kind of int in Python.
        raise StatsBotError(f"The {key} must be a whole number from {low:,} to {high:,}.")
    return value


def _id(value) -> int:
    if not isinstance(value, str) or not (value.isascii() and value.isdecimal()) or len(value) > 20 \
            or not 0 < int(value) < 2**63:
        raise StatsBotError("That is not a Discord ID.")
    return int(value)


def _days(request, allowed=tuple(PERIODS), usual: int = 28) -> int:
    text = request.query.get("days", str(usual))
    if text not in map(str, allowed):
        raise StatsBotError("That period does not exist.")
    return int(text)


def _sort(request) -> str:
    sort = request.query.get("sort", "messages")
    if sort not in MEASURES:
        raise StatsBotError("The list cannot be sorted like that.")
    return sort


def _page(request, rows: list) -> tuple[list, dict]:
    page = request.query.get("page", "1")
    if not (page.isascii() and page.isdecimal()) or len(page) > 7 or int(page) < 1:
        raise StatsBotError("That page does not exist.")
    start = (int(page) - 1) * PER_PAGE
    return rows[start:start + PER_PAGE], {"total": len(rows), "per_page": PER_PAGE}


class Endpoints:
    def __init__(self, service: StatsService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/status", self.status),
            ("GET", "/overview", self.overview),
            ("GET", "/channels", self.channels),
            ("GET", "/channel", self.channel),
            ("GET", "/members", self.members),
            ("GET", "/member", self.member),
            ("POST", "/member/forget", self.forget),
            ("GET", "/quiet", self.quiet),
            ("GET", "/roles", self.roles),
            ("POST", "/roles", self.set_role),
            ("POST", "/roles/delete", self.remove_role),
            ("GET", "/excluded", self.excluded),
            ("POST", "/excluded", self.exclude),
            ("POST", "/excluded/delete", self.include),
            ("POST", "/report", self.report),
            ("POST", "/reset", self.reset),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    # ------------------------------------------------------------- statistics

    async def status(self, request) -> dict:
        guild = self.service.guild
        return {
            "connected": guild is not None, "problems": self.service.problems(guild) if guild else [],
            "since": iso(self.service.first_day), "today": iso(self.service.today()),
            "timezone": str(self.service.config.zone), "report": self.service.config.report,
        }

    async def overview(self, request) -> dict:
        return await self.service.overview(_days(request))

    async def channels(self, request) -> dict:
        rows, about = _page(request, await self.service.channels(_days(request), _sort(request)))
        return {"channels": rows, **about}

    async def channel(self, request) -> dict:
        channel = self.service.require_guild().get_channel(_id(request.query.get("id")))
        if not isinstance(channel, COUNTED):
            raise StatsBotError("That channel no longer exists.", 404)
        return await self.service.channel_details(channel, _days(request))

    async def members(self, request) -> dict:
        search = request.query.get("q", "").strip()
        if len(search) > MAX_SEARCH:
            raise StatsBotError("The search text is too long.")
        rows, about = _page(request, await self.service.members(_days(request), _sort(request), search))
        return {"members": rows, **about}

    async def member(self, request) -> dict:
        member = self.service.member(_id(request.query.get("id")))
        return await self.service.member_details(member, _days(request))

    async def forget(self, request) -> dict:
        await self.service.forget(_id((await _read(request)).get("id")))
        return {}

    async def quiet(self, request) -> dict:
        found = await self.service.quiet(_days(request, QUIET_DAYS, 30))
        rows, about = _page(request, found["members"])
        return {"missing_days": found["missing_days"], "members": rows, **about}

    # ------------------------------------------------------------------ roles

    async def roles(self, request) -> dict:
        guild, rules, rows, choices = self.service.guild, self.service.roles.rules, [], []
        for role_id, rule in rules.items():
            role = guild.get_role(role_id) if guild else None
            waits = rule["kind"] == "quiet" and self.service.first_day + rule["days"] > self.service.today()
            rows.append({
                "id": str(role_id), **rule, "name": role.name if role else f"Role {role_id}",
                "color": str(role.color) if role and role.color.value else None,
                "members": len(await self.service.store.given(role_id)),
                "starts": iso(self.service.first_day + rule["days"]) if waits else None,
                "problem": role_problem(guild, role) if guild else None,
            })
        if guild:
            choices = [
                {"id": str(role.id), "name": role.name} for role in sorted(guild.roles, reverse=True)
                if not role.is_default() and not role.managed and not powers(role)
                and role.id != self.service.config.need_role_id
            ]
        return {"connected": guild is not None, "rules": rows, "roles": choices, "max_days": MAX_DAYS,
                "max_amount": MAX_AMOUNT, "running": self.service.roles.running}

    async def set_role(self, request) -> dict:
        body = await _read(request)
        kind = body.get("kind")
        if kind not in KINDS:
            raise StatsBotError("Choose what members need to do for the role.")
        amount = 0 if kind == "quiet" else _number(body, "amount", 1, MAX_AMOUNT)
        await self.service.set_rule(_id(body.get("id")), kind, amount, _number(body, "days", 1, MAX_DAYS))
        return await self.roles(request)

    async def remove_role(self, request) -> dict:
        await self.service.remove_rule(_id((await _read(request)).get("id")))
        return await self.roles(request)

    # --------------------------------------------------------------- left out

    async def excluded(self, request) -> dict:
        guild, taken, rows, channels, roles = self.service.guild, self.service.excluded, [], [], []
        for item_id, kind in taken.items():
            if kind == "member":
                continue        # Their own decision, which is nobody else's business.
            find = (guild.get_role if kind == "role" else guild.get_channel) if guild else lambda _: None
            item = find(item_id)
            rows.append({"id": str(item_id), "kind": kind, "name": item.name if item else f"Deleted {kind} {item_id}"})
        if guild:
            kinds = (*COUNTED, discord.CategoryChannel)
            channels = [
                {"id": str(c.id), "name": c.name, "category": isinstance(c, discord.CategoryChannel)}
                for c in guild.channels if isinstance(c, kinds) and c.id not in taken
            ]
            roles = [{"id": str(role.id), "name": role.name} for role in sorted(guild.roles, reverse=True)
                     if not role.is_default() and role.id not in taken]
        return {"connected": guild is not None, "excluded": rows, "channels": channels, "roles": roles}

    async def exclude(self, request) -> dict:
        body = await _read(request)
        if body.get("kind") not in ("channel", "role"):
            raise StatsBotError("Choose a channel or a role.")
        await self.service.exclude(body["kind"], _id(body.get("id")))
        return await self.excluded(request)

    async def include(self, request) -> dict:
        await self.service.include(_id((await _read(request)).get("id")))
        return await self.excluded(request)

    # --------------------------------------------------------------- settings

    async def report(self, request) -> dict:
        return {"channel": await self.service.post_report()}

    async def reset(self, request) -> dict:
        if (await _read(request)).get("confirm") is not True:
            raise StatsBotError("This has to be confirmed.")
        await self.service.start_over()
        return {}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        values = (await _read(request)).get("values")
        name = values.get("timezone") if isinstance(values, dict) else None
        if isinstance(name, str) and zone(name) is None:
            raise StatsBotError("That time zone does not exist. Use a name such as Europe/Berlin.")
        await self.form.save(values)
        await self.service.settings_changed()
        return await self.form.describe()


def register(plugin, service: StatsService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (StatsBotError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the StatsBot page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The StatsBot page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
