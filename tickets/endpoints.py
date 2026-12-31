"""What the dashboard page may call, at /api/plugin/tickets/..."""

import functools
import json

import discord
from aiohttp import web

from . import panel as panel_rules
from .errors import TicketError
from .service import DASHBOARD, MAX_REASON, TicketService
from .settings_form import SettingsError, SettingsForm
from .store import STATUS_FILTERS

MAX_BODY = 64 * 1024
MAX_SEARCH = 100
PAGE_SIZE = 20
MAX_PAGE = 100_000


def _whole_number(value, name: str, highest: int = 2**63 - 1) -> int:
    """A positive number sent as a number or as text, which Discord ids must be."""
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
        value = int(value)
    # bool is a kind of int in Python.
    if type(value) is not int or not 0 < value <= highest:
        raise TicketError(f"'{name}' must be a whole number.")
    return value


async def _read_object(request) -> dict:
    if (request.content_length or 0) > MAX_BODY:
        raise TicketError("The request is too large.", 413)
    raw = await request.read()
    if len(raw) > MAX_BODY:
        raise TicketError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise TicketError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise TicketError("The request must be a JSON object.")
    return body


def _id(value: int | None) -> str | None:
    """Discord ids are too large for JavaScript numbers."""
    return None if value is None else str(value)


def _public(ticket: dict) -> dict:
    claimed = ticket["claimed_by"] is not None
    return {
        "id": ticket["id"],
        "status": "claimed" if ticket["status"] == "open" and claimed else ticket["status"],
        "subject": ticket["subject"],
        "category": ticket["category_label"],
        "opener_id": _id(ticket["opener_id"]),
        "opener_name": ticket["opener_name"],
        "claimed_by": _id(ticket["claimed_by"]),
        "claimed_by_name": ticket["claimed_by_name"],
        "kind": ticket["kind"],
        "thread_id": _id(ticket["thread_id"]),
        "thread_deleted": bool(ticket["thread_deleted"]),
        "created_at": ticket["created_at"],
        "last_activity_at": ticket["last_activity_at"],
        "closed_at": ticket["closed_at"],
        "closed_by_name": ticket["closed_by_name"],
        "close_reason": ticket["close_reason"],
    }


class Endpoints:
    def __init__(self, service: TicketService, form: SettingsForm):
        self.service = service
        self.form = form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/options", self.options),
            ("GET", "/tickets", self.tickets),
            ("GET", "/ticket", self.ticket),
            ("POST", "/ticket/close", self.close),
            ("POST", "/ticket/reopen", self.reopen),
            ("POST", "/ticket/delete", self.delete),
            ("GET", "/panels", self.panels),
            ("POST", "/panels", self.create_panel),
            ("PUT", "/panels", self.save_panel),
            ("POST", "/panels/publish", self.publish),
            ("POST", "/panels/delete", self.delete_panel),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    def guarded(self, handler):
        """Doppler shows the text of an unhandled exception, so none may escape."""

        @functools.wraps(handler)
        async def wrapper(request):
            try:
                return await handler(request)
            except (TicketError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                self.service.log.exception("A ticket request from the dashboard failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return wrapper

    async def overview(self, request):
        return await self.service.overview()

    async def options(self, request):
        return await self.service.options()

    async def tickets(self, request):
        status = request.query.get("status", "all")
        if status not in STATUS_FILTERS:
            raise TicketError("Unknown status.")
        category = request.query.get("category", "")
        text = request.query.get("q", "").strip()
        if len(category) > 16 or len(text) > MAX_SEARCH:
            raise TicketError("The search is too long.")
        page = _whole_number(request.query.get("page", "1"), "page", MAX_PAGE)
        tickets, total, categories = await self.service.search(
            status, category, text, PAGE_SIZE, (page - 1) * PAGE_SIZE
        )
        return {
            "tickets": [_public(ticket) for ticket in tickets],
            "total": total,
            "page": page,
            "pages": max(1, -(-total // PAGE_SIZE)),
            "categories": categories,
        }

    async def ticket(self, request):
        ticket, events = await self.service.details(_whole_number(request.query.get("id"), "id"))
        return {
            "ticket": _public(ticket),
            "events": [{**event, "actor_id": _id(event["actor_id"])} for event in events],
        }

    async def close(self, request):
        body = await _read_object(request)
        ticket_id = _whole_number(body.get("id"), "id")
        reason = body.get("reason", "")
        if not isinstance(reason, str):
            raise TicketError("The reason must be text.")
        reason = " ".join(reason.split())
        if len(reason) > MAX_REASON:
            raise TicketError(f"The reason can have at most {MAX_REASON} characters.")
        return {"id": ticket_id, "warning": await self.service.close(ticket_id, DASHBOARD, reason)}

    async def reopen(self, request):
        ticket_id = _whole_number((await _read_object(request)).get("id"), "id")
        await self.service.reopen(ticket_id, DASHBOARD)
        await self.service.show_state(ticket_id)
        return {"id": ticket_id}

    async def delete(self, request):
        ticket_id = _whole_number((await _read_object(request)).get("id"), "id")
        return {"id": ticket_id, "transcript": await self.service.delete(ticket_id, DASHBOARD)}

    def _panel(self, stored: dict) -> dict:
        guild = self.service.guild
        channel = guild.get_channel(stored["channel_id"]) if guild and stored["channel_id"] else None
        return {
            "id": stored["id"],
            "panel": stored["draft"],
            "published": stored["message_id"] is not None,
            "changed": stored["message_id"] is not None and stored["draft"] != stored["published"],
            "channel_id": _id(stored["channel_id"]),
            "channel_name": channel.name if channel else None,
        }

    async def _all_panels(self, **extra) -> dict:
        return {
            "panels": [self._panel(stored) for stored in await self.service.panels()],
            "new_panel": panel_rules.DEFAULT_PANEL,
            "limits": {
                "panels": panel_rules.MAX_PANELS,
                "name": panel_rules.MAX_NAME,
                "categories": panel_rules.MAX_CATEGORIES,
                "title": panel_rules.MAX_TITLE,
                "description": panel_rules.MAX_DESCRIPTION,
                "label": panel_rules.MAX_LABEL,
                "category_description": panel_rules.MAX_CATEGORY_DESCRIPTION,
                "emoji": panel_rules.MAX_EMOJI,
                "greeting": panel_rules.MAX_GREETING,
                "roles": panel_rules.MAX_ROLES,
                "placeholder": panel_rules.MAX_PLACEHOLDER,
            },
            **extra,
        }

    async def panels(self, request):
        return await self._all_panels()

    async def create_panel(self, request):
        panel_id = await self.service.create_panel((await _read_object(request)).get("panel"))
        return await self._all_panels(id=panel_id)

    async def save_panel(self, request):
        body = await _read_object(request)
        panel_id = _whole_number(body.get("id"), "id")
        await self.service.save_panel(panel_id, body.get("panel"))
        return await self._all_panels(id=panel_id)

    async def delete_panel(self, request):
        panel_id = _whole_number((await _read_object(request)).get("id"), "id")
        return await self._all_panels(warning=await self.service.delete_panel(panel_id))

    async def publish(self, request):
        body = await _read_object(request)
        panel_id = _whole_number(body.get("id"), "id")
        channel_id = _whole_number(body.get("channel_id"), "channel_id")
        # validate_panel(None) explains a missing panel; publish(raw=None) would use the draft.
        panel = panel_rules.validate_panel(body.get("panel"))
        guild = self.service.guild
        if guild is None:
            raise TicketError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise TicketError("That text channel does not exist.", 404)
        result = await self.service.publish(channel, panel_id, panel)
        return await self._all_panels(
            id=panel_id, updated=result["updated"], message_id=_id(result["message_id"]), warning=result["warning"]
        )

    async def settings(self, request):
        return await self.form.describe()

    async def save_settings(self, request):
        await self.form.save((await _read_object(request)).get("values"))
        errors = [problem for problem in await self.service.problems() if problem["level"] == "error"]
        return {**await self.form.describe(), "problems": len(errors)}


def register_endpoints(plugin, service: TicketService):
    form = SettingsForm(plugin, voice=("log_channel_id",))
    endpoints = Endpoints(service, form)
    try:
        for method, path, handler in endpoints.routes():
            plugin.ctx.add_endpoint(method, path, endpoints.guarded(handler))
    except PermissionError:
        plugin.log.warning(
            "The Tickets page is off because this plugin's source is not trusted. Tickets still work in Discord."
        )
    else:
        form.hide_generated_form()
