"""What the dashboard page may call, at /api/plugin/ruleswriter/..."""

import base64
import functools
import json
from dataclasses import replace

import discord
from aiohttp import web

from . import rules as model
from .library import examples, ready_made
from .rules import RulesError, RuleSet
from .service import PICTURE_PERMISSION, RulesWriterService

MAX_BODY = 512 * 1024
MAX_UPLOAD = 3 * 1024 * 1024  # 2 MB, written as text.
KINDS = {"png": "png", "jpg": "jpeg", "gif": "gif", "webp": "webp"}


def _id(value, name: str) -> int:
    """A Discord or database ID, sent as text. Empty or null is 0."""
    if value in (None, ""):
        return 0
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20 and int(value) < 2**63:
        return int(value)
    raise RulesError(f"'{name}' must be an ID.")


def _text(raw: dict, key: str) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise RulesError(f"'{key}' must be text.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise RulesError("The text contains characters that cannot be saved.") from None
    return value


def _choice(raw: dict, key: str, allowed):
    value = raw.get(key)
    # Compared with their types, because 1 == True in Python.
    if not any(type(value) is type(choice) and value == choice for choice in allowed):
        raise RulesError(f"'{key}' has no such choice.")
    return value


async def _read_object(request, limit: int = MAX_BODY) -> dict:
    # In pieces, because request.read() stops at 1 MB.
    raw = bytearray()
    async for piece in request.content.iter_chunked(64 * 1024):
        raw += piece
        if len(raw) > limit:
            raise RulesError("The request is too large.", 413)
    try:
        body = json.loads(bytes(raw))
    except (ValueError, RecursionError):
        raise RulesError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise RulesError("The request must be a JSON object.")
    return body


def read_rules(raw, bot) -> RuleSet:
    """Clean rules from what the page sent."""
    if not isinstance(raw, dict) or not isinstance(raw.get("rules"), list):
        raise RulesError("The rules must be a JSON object with a list of rules.")
    if len(raw["rules"]) > model.MAX_RULES:
        raise RulesError(f"There can be at most {model.MAX_RULES} rules in one set.")
    if not all(isinstance(rule, dict) for rule in raw["rules"]):
        raise RulesError("Every rule must be a JSON object.")
    return RuleSet(
        title=model.clean_title(_text(raw, "title")),
        intro=model.clean_text(_text(raw, "intro"), "The introduction", model.MAX_INTRO),
        footer=model.clean_line(_text(raw, "footer"), "The footer", model.MAX_FOOTER),
        colour=model.clean_colour(_text(raw, "colour")),
        look=_choice(raw, "look", model.LOOKS), numbering=_choice(raw, "numbering", model.NUMBERINGS),
        image=model.clean_picture(_text(raw, "image"), "The large image"),
        image_on_top=_choice(raw, "image_on_top", (True, False)),
        thumbnail=model.clean_picture(_text(raw, "thumbnail"), "The small picture"),
        show_updated=_choice(raw, "show_updated", (True, False)),
        rules=tuple(
            model.clean_rule(_text(rule, "title"), _text(rule, "text"), _text(rule, "emoji"), bot)
            for rule in raw["rules"]
        ),
    )


def _content(rules: RuleSet) -> dict:
    """What people write, in the form that read_rules() takes back."""
    return {
        **{key: getattr(rules, key) for key in (
            "title", "intro", "footer", "look", "numbering", "image", "image_on_top", "thumbnail", "show_updated",
        )},
        "colour": f"#{rules.colour:06x}",
        "rules": [{"title": rule.title, "text": rule.text, "emoji": rule.emoji} for rule in rules.rules],
    }


class Endpoints:
    def __init__(self, service: RulesWriterService):
        self.service = service

    def routes(self):
        return (
            ("GET", "/rules", self.rules),
            ("POST", "/rules/save", self.save),
            ("POST", "/rules/delete", self.delete),
            ("GET", "/options", self.options),
            ("GET", "/library", self.library),
            ("POST", "/pictures", self.upload),
            ("GET", "/picture", self.picture),
        )

    def guarded(self, handler):
        """Doppler shows the text of an unhandled exception, so none may escape."""

        @functools.wraps(handler)
        async def wrapper(request):
            try:
                return await handler(request)
            except RulesError as error:
                return web.json_response({"message": error.message.replace("`", "")}, status=error.status)
            except Exception:
                self.service.log.exception("A Rules Writer request from the dashboard failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return wrapper

    async def rules(self, request):
        guild = self.service.require_guild()
        sets = []
        for rules in await self.service.all():
            channel = guild.get_channel(rules.channel_id) if rules.message_id else None
            sets.append({
                "id": str(rules.id), **_content(rules), "updated_at": rules.updated_at,
                "channel_id": str(channel.id) if channel else None, "channel_name": channel.name if channel else None,
            })
        return {
            "sets": sets,
            "limits": {
                "sets": model.MAX_SETS, "rules": model.MAX_RULES, "title": model.MAX_TITLE, "intro": model.MAX_INTRO,
                "rule_title": model.MAX_RULE_TITLE, "rule_text": model.MAX_RULE_TEXT, "footer": model.MAX_FOOTER,
                "address": model.MAX_ADDRESS, "embeds": model.MAX_EMBEDS, "description": model.MAX_DESCRIPTION,
                "total": model.MAX_TOTAL,
            },
        }

    async def save(self, request):
        body = await _read_object(request)
        rules = read_rules(body.get("rules"), self.service.bot)
        rules = replace(rules, id=_id(body.get("id"), "id"))
        saved, warning = await self.service.save(rules, _id(body.get("channel_id"), "channel_id"))
        return {"id": str(saved.id), "warning": warning or None}

    async def delete(self, request):
        set_id = _id((await _read_object(request)).get("id"), "id")
        return {"warning": await self.service.delete(set_id) or None}

    async def library(self, request):
        return {
            "rules": ready_made(),
            "examples": [{"id": key, "name": name, **_content(rules)} for key, (name, rules) in examples().items()],
        }

    async def options(self, request):
        guild = self.service.require_guild()
        rules_channel = guild.rules_channel
        return {
            "rules_channel_id": str(rules_channel.id) if rules_channel else None,
            "channels": [
                {
                    "id": str(channel.id), "name": channel.name, "category": category.name if category else "",
                    # Text can link to every channel, but rules go in a text channel.
                    "text": isinstance(channel, discord.TextChannel),
                    "missing": self.service.missing_permissions(guild, channel, True),
                }
                for category, channels in guild.by_category() for channel in channels
            ],
            "only_for_pictures": PICTURE_PERMISSION[1],
            "roles": [
                {"id": str(role.id), "name": role.name}
                for role in sorted(guild.roles, reverse=True) if not role.is_default()
            ],
            "emojis": [
                {"text": str(emoji), "name": emoji.name, "url": str(emoji.url)}
                for emoji in guild.emojis if emoji.is_usable()
            ],
        }

    async def upload(self, request):
        data = (await _read_object(request, MAX_UPLOAD)).get("data")
        try:
            content = base64.b64decode(data, validate=True) if isinstance(data, str) else b""
        except ValueError:
            content = b""
        if not content:
            raise RulesError("The picture did not arrive completely.")
        return {"id": await self.service.add_picture(content)}

    async def picture(self, request):
        match = model.UPLOAD.fullmatch("upload:" + request.query.get("id", ""))
        if match is None:
            raise RulesError("'id' must name an uploaded picture.")
        data = await self.service.picture(match[1])
        return {"data": f"data:image/{KINDS[match[2]]};base64,{base64.b64encode(data).decode()}"}


def register_endpoints(plugin, service: RulesWriterService):
    """Offer the page's endpoints, or explain why there is no page."""
    endpoints = Endpoints(service)
    try:
        for method, path, handler in endpoints.routes():
            plugin.ctx.add_endpoint(method, path, endpoints.guarded(handler))
    except PermissionError:
        plugin.log.warning(
            "The Rules Writer page is unavailable because its source is not trusted. The slash commands work. To get "
            "the page, trust the source under Plugins > Sources and reload this plugin."
        )
