"""What the dashboard page may call, at /api/plugin/reactionroles/..."""

import functools
import json

import discord
from aiohttp import web

from . import panel as rules
from .panel import Entry, Panel, RoleError
from .service import NEW_ROLE, ReactionRolesService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024


def _id(value, name: str) -> int:
    """A Discord or panel ID, sent as text. Empty or null is 0."""
    if value in (None, ""):
        return 0
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20 and int(value) < 2**63:
        return int(value)
    raise RoleError(f"'{name}' must be an ID.")


def _text(raw: dict, key: str) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise RoleError(f"'{key}' must be text.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise RoleError("The text contains characters that cannot be saved.") from None
    return value


async def _read_object(request) -> dict:
    if (request.content_length or 0) > MAX_BODY:
        raise RoleError("The request is too large.", 413)
    raw = await request.read()
    if len(raw) > MAX_BODY:
        raise RoleError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise RoleError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise RoleError("The request must be a JSON object.")
    return body


def read_panel(raw, bot) -> Panel:
    """A clean panel from what the page sent."""
    if not isinstance(raw, dict) or not isinstance(raw.get("entries"), list):
        raise RoleError("The message must be a JSON object with entries.")
    if len(raw["entries"]) > rules.MAX_ROLES:
        raise RoleError(f"A message can have at most {rules.MAX_ROLES} answers.")
    if raw.get("style") not in rules.STYLES:
        raise RoleError("Unknown style.")
    limit = raw.get("limit")
    # bool is a kind of int in Python.
    if type(limit) is not int or not 0 <= limit <= rules.MAX_ROLES:
        raise RoleError(f"The limit must be a whole number from 0 to {rules.MAX_ROLES}.")
    return Panel(
        title=rules.clean_line(_text(raw, "title"), "The title", rules.MAX_TITLE, required=True),
        description=rules.clean_text(_text(raw, "description"), "The text", rules.MAX_DESCRIPTION),
        colour=rules.clean_colour(_text(raw, "colour")), style=raw["style"], limit=limit,
        entries=tuple(_read_entry(entry, bot) for entry in raw["entries"]),
    )


def _read_entry(raw, bot) -> Entry:
    if not isinstance(raw, dict):
        raise RoleError("Every answer must be a JSON object.")
    role = raw.get("role")
    # Leaving the choice open must not quietly turn a role question into a poll.
    if role not in ("new", "none") and not _id(role, "role"):
        raise RoleError("Choose a role for every answer.")
    return Entry(
        role_id={"new": NEW_ROLE, "none": 0}[role] if role in ("new", "none") else _id(role, "role"),
        label=rules.clean_line(_text(raw, "label"), "An answer's text", rules.MAX_LABEL),
        emoji=rules.clean_emoji(_text(raw, "emoji"), bot),
        description=rules.clean_line(
            _text(raw, "description"), "An answer's description", rules.MAX_ROLE_DESCRIPTION
        ),
    )


class Endpoints:
    def __init__(self, service: ReactionRolesService, form: SettingsForm):
        self.service = service
        self.form = form

    def routes(self):
        return (
            ("GET", "/panels", self.panels),
            ("POST", "/panels/save", self.save),
            ("POST", "/panels/delete", self.delete),
            ("GET", "/options", self.options),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    def guarded(self, handler):
        """Doppler shows the text of an unhandled exception, so none may escape."""

        @functools.wraps(handler)
        async def wrapper(request):
            try:
                return await handler(request)
            except (RoleError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                self.service.log.exception("A Reaction Roles request from the dashboard failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return wrapper

    def _public(self, panel: Panel, problems: list[str]) -> dict:
        guild = self.service.guild
        channel = guild.get_channel(panel.channel_id) if guild and panel.message_id else None
        return {
            "id": str(panel.id),
            "title": panel.title,
            "description": panel.description,
            "colour": f"#{panel.colour:06x}",
            "style": panel.style,
            "limit": panel.limit,
            "entries": [
                {
                    "role": str(entry.role_id) if entry.role_id else "none",
                    "label": entry.label, "emoji": entry.emoji, "description": entry.description,
                } for entry in panel.entries
            ],
            "channel_id": str(panel.channel_id) if channel else None,
            "channel_name": channel.name if channel else None,
            "problems": problems,
        }

    async def panels(self, request):
        hold_up, panels = await self.service.page()
        return {
            "hold_up": hold_up,
            "panels": [self._public(panel, problems) for panel, problems in panels],
            "limits": {
                "panels": rules.MAX_PANELS, "roles": rules.MAX_ROLES, "reactions": rules.MAX_REACTIONS,
                "title": rules.MAX_TITLE, "description": rules.MAX_DESCRIPTION, "label": rules.MAX_LABEL,
                "role_description": rules.MAX_ROLE_DESCRIPTION,
            },
        }

    async def save(self, request):
        body = await _read_object(request)
        panel = read_panel(body.get("panel"), self.service.bot)
        panel_id, warning = await self.service.save_panel(
            _id(body.get("id"), "id"), panel, _id(body.get("channel_id"), "channel_id")
        )
        return {"id": str(panel_id), "warning": warning or None}

    async def delete(self, request):
        panel_id = _id((await _read_object(request)).get("id"), "id")
        return {"warning": await self.service.delete_panel(panel_id) or None}

    async def options(self, request):
        roles = await self.service.role_choices()
        guild = self.service.guild
        if guild is None:
            raise RoleError("The bot is still connecting to Discord. Try again in a moment.", 503)
        return {
            "roles": [
                {"id": str(role.id), "name": role.name, "problem": problem} for role, problem in roles
            ],
            "channels": [
                {
                    "id": str(channel.id), "name": channel.name, "category": category.name if category else "",
                    "missing": {
                        style: self.service.missing_permissions(guild, channel, style) for style in rules.STYLES
                    },
                }
                for category, channels in guild.by_category() for channel in channels
                if isinstance(channel, discord.TextChannel)
            ],
            "emojis": [
                {"text": str(emoji), "name": emoji.name, "url": str(emoji.url)}
                for emoji in guild.emojis if emoji.is_usable()
            ],
        }

    async def settings(self, request):
        return await self.form.describe()

    async def save_settings(self, request):
        await self.form.save((await _read_object(request)).get("values"))
        hold_up = (await self.service.page())[0] if self.service.guild else None
        return {**await self.form.describe(), "hold_up": hold_up}


def register_endpoints(plugin, service: ReactionRolesService):
    form = SettingsForm(plugin)
    endpoints = Endpoints(service, form)
    try:
        for method, path, handler in endpoints.routes():
            plugin.ctx.add_endpoint(method, path, endpoints.guarded(handler))
    except PermissionError:
        plugin.log.warning(
            "The Reaction Roles page is off because this plugin's source is not trusted. /role-panel still works."
        )
    else:
        form.hide_generated_form()
