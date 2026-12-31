"""What the dashboard page may call, at /api/plugin/verifier/..."""

import functools
import json

import discord
from aiohttp import web

from . import panel as panel_rules
from .challenge import describe
from .errors import VerifierError
from .service import DASHBOARD, MAX_REASON, VerifierService
from .settings_form import SettingsError, SettingsForm
from .store import STATUSES

MAX_BODY = 32 * 1024
MAX_SEARCH = 100
PAGE_SIZE = 20
MAX_PAGE = 100_000
MAX_CHANNELS = 1000


def _whole_number(value, name: str, highest: int = 2**63 - 1) -> int:
    """A positive number sent as a number or as text, which Discord ids must be."""
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
        value = int(value)
    # bool is a kind of int in Python.
    if type(value) is not int or not 0 < value <= highest:
        raise VerifierError(f"'{name}' must be a whole number.")
    return value


async def _read_object(request) -> dict:
    if (request.content_length or 0) > MAX_BODY:
        raise VerifierError("The request is too large.", 413)
    raw = await request.read()
    if len(raw) > MAX_BODY:
        raise VerifierError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise VerifierError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise VerifierError("The request must be a JSON object.")
    return body


def _id(value: int | None) -> str | None:
    """Discord ids are too large for JavaScript numbers."""
    return None if value is None else str(value)


def _channels(value) -> list[int]:
    if not isinstance(value, list) or len(value) > MAX_CHANNELS:
        raise VerifierError("'keep' must be a list of channels.")
    return [_whole_number(item, "keep") for item in value]


def _public(record: dict) -> dict:
    return {
        "id": _id(record["user_id"]),
        "name": record["name"],
        "status": record["status"],
        "reasons": describe(record["reasons"]),
        "attempts": record["attempts"],
        "joined_at": record["joined_at"],
        "changed_at": record["changed_at"],
    }


class Endpoints:
    def __init__(self, service: VerifierService, form: SettingsForm):
        self.service = service
        self.form = form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/options", self.options),
            ("POST", "/existing", self.existing),
            ("POST", "/setup/plan", self.plan_setup),
            ("POST", "/setup", self.start_setup),
            ("POST", "/setup/undo", self.undo_setup),
            ("GET", "/members", self.members),
            ("GET", "/member", self.member),
            ("POST", "/member/approve", self.approve),
            ("POST", "/member/reject", self.reject),
            ("GET", "/panel", self.panel),
            ("PUT", "/panel", self.save_panel),
            ("POST", "/panel/publish", self.publish),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    def guarded(self, handler):
        """Doppler shows the text of an unhandled exception, so none may escape."""

        @functools.wraps(handler)
        async def wrapper(request):
            try:
                return await handler(request)
            except (VerifierError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                self.service.log.exception("A verifier request from the dashboard failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return wrapper

    async def overview(self, request):
        return await self.service.overview()

    async def options(self, request):
        return {"channels": await self.service.options()}

    async def existing(self, request):
        return await self.service.start_backfill()

    async def plan_setup(self, request):
        body = await _read_object(request)
        plan = await self.service.plan_setup(None if body.get("keep") is None else _channels(body["keep"]))
        return {key: value for key, value in plan.items() if key != "changes"}

    async def start_setup(self, request):
        body = await _read_object(request)
        shown = body.get("plan")
        if not isinstance(shown, str) or len(shown) != 64:
            raise VerifierError("Check the changes before you start the setup.")
        return await self.service.start_setup(_channels(body.get("keep")), shown)

    async def undo_setup(self, request):
        delete = (await _read_object(request)).get("delete", False)
        if not isinstance(delete, bool):
            raise VerifierError("'delete' must be true or false.")
        return await self.service.undo_setup(delete)

    async def members(self, request):
        status = request.query.get("status", "all")
        if status != "all" and status not in STATUSES:
            raise VerifierError("Unknown status.")
        text = request.query.get("q", "").strip()
        if len(text) > MAX_SEARCH:
            raise VerifierError("The search is too long.")
        page = _whole_number(request.query.get("page", "1"), "page", MAX_PAGE)
        records, total = await self.service.search(status, text, PAGE_SIZE, (page - 1) * PAGE_SIZE)
        return {
            "members": [_public(record) for record in records],
            "total": total,
            "page": page,
            "pages": max(1, -(-total // PAGE_SIZE)),
        }

    async def member(self, request):
        record, events = await self.service.details(_whole_number(request.query.get("id"), "id"))
        return {
            "member": _public(record),
            "events": [{**event, "actor_id": _id(event["actor_id"])} for event in events],
        }

    async def approve(self, request):
        user_id = _whole_number((await _read_object(request)).get("id"), "id")
        await self.service.approve(user_id, DASHBOARD)
        return {"id": _id(user_id)}

    async def reject(self, request):
        body = await _read_object(request)
        user_id = _whole_number(body.get("id"), "id")
        reason = body.get("reason", "")
        if not isinstance(reason, str):
            raise VerifierError("The reason must be text.")
        reason = " ".join(reason.split())
        if len(reason) > MAX_REASON:
            raise VerifierError(f"The reason can have at most {MAX_REASON} characters.")
        await self.service.reject(user_id, DASHBOARD, reason)
        return {"id": _id(user_id)}

    def _panel_response(self, stored: dict) -> dict:
        guild = self.service.guild
        channel = guild.get_channel(stored["channel_id"]) if guild and stored["channel_id"] else None
        return {
            "panel": stored["draft"],
            "published": stored["message_id"] is not None,
            "changed": stored["message_id"] is not None and stored["draft"] != stored["published"],
            "channel_id": _id(stored["channel_id"]),
            "channel_name": channel.name if channel else None,
            "limits": {
                "title": panel_rules.MAX_TITLE,
                "description": panel_rules.MAX_DESCRIPTION,
                "button": panel_rules.MAX_LABEL,
            },
        }

    async def panel(self, request):
        return self._panel_response(await self.service.panel())

    async def save_panel(self, request):
        await self.service.save_panel((await _read_object(request)).get("panel"))
        return self._panel_response(await self.service.panel())

    async def publish(self, request):
        body = await _read_object(request)
        channel_id = _whole_number(body.get("channel_id"), "channel_id")
        # validate_panel(None) explains a missing panel; publish(raw=None) would use the draft.
        panel = panel_rules.validate_panel(body.get("panel"))
        guild = self.service.guild
        if guild is None:
            raise VerifierError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise VerifierError("That text channel does not exist.", 404)
        result = await self.service.publish(channel, panel)
        return {
            **self._panel_response(await self.service.panel()),
            "updated": result["updated"],
            "message_id": _id(result["message_id"]),
            "warning": result["warning"],
        }

    async def settings(self, request):
        return await self.form.describe()

    async def save_settings(self, request):
        await self.form.save((await _read_object(request)).get("values"))
        errors = [problem for problem in await self.service.problems() if problem["level"] == "error"]
        return {**await self.form.describe(), "problems": len(errors)}


def register_endpoints(plugin, service: VerifierService):
    form = SettingsForm(plugin, given=("verified_role_id",))
    endpoints = Endpoints(service, form)
    try:
        for method, path, handler in endpoints.routes():
            plugin.ctx.add_endpoint(method, path, endpoints.guarded(handler))
    except PermissionError:
        plugin.log.warning(
            "The Verifier page is off because this plugin's source is not trusted. Verification still works in Discord."
        )
    else:
        form.hide_generated_form()
