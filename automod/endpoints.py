"""What the dashboard page may call, at /api/plugin/automod/..."""

import functools
import json
import time

import discord
from aiohttp import web

from . import clash
from . import config as settings_config
from .config import EVERYWHERE, RULES
from .durations import LONGEST
from .errors import ModerationError, tracked
from .moderation import ACTIONS, DASHBOARD, MAX_REASON, Known, name_of
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 256 * 1024
MAX_SEARCH = 100
MAX_TEXT = 4000
MAX_LISTED = 25
MAX_RECENT = 50
MAX_HISTORY = 200


def _whole_number(value, name: str, highest: int = 2**63 - 1) -> int:
    """A positive number sent as a number or as text, which Discord ids must be."""
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
        value = int(value)
    # bool is a kind of int in Python.
    if type(value) is not int or not 0 < value <= highest:
        raise ModerationError(f"'{name}' must be a whole number.")
    return value


async def _read_object(request) -> dict:
    if (request.content_length or 0) > MAX_BODY:
        raise ModerationError("The request is too large.", 413)
    raw = await request.read()
    if len(raw) > MAX_BODY:
        raise ModerationError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise ModerationError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise ModerationError("The request must be a JSON object.")
    return body


def _text(body: dict, name: str, most: int) -> str:
    value = body.get(name, "")
    if not isinstance(value, str) or len(value) > most:
        raise ModerationError(f"'{name}' must be text with at most {most} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ModerationError(f"'{name}' contains characters that cannot be used.") from None
    return value.strip()


def _case(case: dict) -> dict:
    """Discord ids are too large for JavaScript numbers."""
    return {
        **{key: case[key] for key in ("id", "user_name", "action", "reason", "by_name", "ends_at", "created_at")},
        "user_id": str(case["user_id"]),
    }


def _running(item: dict) -> dict:
    return {
        "user_id": str(item["user_id"]), "user_name": item["user_name"], "kind": item["kind"],
        "ends_at": item["ends_at"],
    }


def guarded(handler):
    """Turn expected failures into answers, and never show the text of unexpected ones."""

    @functools.wraps(handler)
    async def wrapper(self, request):
        try:
            return await handler(self, request)
        except (ModerationError, SettingsError) as error:
            return web.json_response({"message": error.message}, status=error.status)
        except Exception:
            self.log.exception("A request from the dashboard page failed.")
            return web.json_response(
                {"message": "Something went wrong. The details are in the bot's log."}, status=500
            )

    return wrapper


class Endpoints:
    def __init__(self, plugin, form: SettingsForm):
        self.log = plugin.log
        self.settings = plugin.settings
        self.moderation = plugin.moderation
        self.checker = plugin.checker
        self.work = self.moderation.work
        self.store = self.moderation.store
        self.form = form

    def routes(self):
        return (
            ("GET", "/overview", self.overview), ("GET", "/members", self.members), ("GET", "/member", self.member),
            ("POST", "/act", self.act), ("POST", "/test", self.test),
            ("POST", "/history/remove", self.remove), ("POST", "/history/clear", self.clear),
            ("GET", "/settings", self.read_settings), ("PUT", "/settings", self.save_settings),
        )

    # ----------------------------------------------------------------- history

    @guarded
    @tracked
    async def overview(self, request):
        guild, config = self.moderation.guild, await self.moderation.config()
        clashing = await clash.notice(self.moderation.bot, self.moderation.missing)
        return {
            "connected": guild is not None,
            "clash": clashing,
            "problems": self.checker.problems(guild, config) if guild else [],
            "totals": await self.store.totals(time.time() - 30 * 86400),
            "recent": [_case(case) for case in await self.store.cases(None, MAX_RECENT)],
            "running": [_running(item) for item in await self.store.running()][:MAX_HISTORY],
        }

    @guarded
    @tracked
    async def members(self, request):
        """People on the server, and people from the history who are gone."""
        text = request.query.get("q", "").strip()[:MAX_SEARCH]
        if not text:
            raise ModerationError("Enter a name or an ID.")
        guild, wanted = self.moderation.require_guild(), text.casefold().lstrip("@")
        found = {}
        for member in guild.members:
            if member.id == guild.me.id:
                continue
            names = (name_of(member), member.display_name)
            if text == str(member.id) or any(wanted in name.casefold() for name in names):
                found[member.id] = {"name": names[0], "display_name": names[1], "here": True}
                if len(found) == MAX_LISTED:
                    break
        for person in await self.store.find_users(wanted, MAX_LISTED):
            if len(found) < MAX_LISTED:
                found.setdefault(person["id"], {"name": person["name"], "display_name": person["name"], "here": False})
        # An ID can stand for somebody who was never here, so that they can be banned beforehand.
        if not found and text.isascii() and text.isdigit() and 15 <= len(text) <= 20 and int(text) < 2**63:
            user = await self._user(int(text))
            found[user.id] = {"name": name_of(user), "display_name": name_of(user), "here": False}
        warned = await self.store.warned(list(found)) if found else {}
        return {"members": [
            {"id": str(user_id), "warnings": warned.get(user_id, 0), **person} for user_id, person in found.items()
        ]}

    async def _user(self, user_id: int):
        """A member, or anybody else Discord or the history knows."""
        guild = self.moderation.require_guild()
        if member := guild.get_member(user_id):
            return member
        if case := await self.store.cases(user_id, 1):
            return Known(user_id, case[0]["user_name"])
        for item in await self.store.running(user_id):
            return Known(user_id, item["user_name"])
        try:
            return await self.moderation.bot.fetch_user(user_id)
        except discord.NotFound:
            raise ModerationError("Discord does not know that ID.", 404) from None
        except discord.HTTPException:
            raise ModerationError("Discord could not be asked who that is. Try again in a moment.", 502) from None

    async def _member(self, user) -> dict:
        here = hasattr(user, "roles")
        muted = here and user.is_timed_out()
        return {
            "id": str(user.id), "name": name_of(user), "here": here, "bot": bool(user.bot),
            "display_name": getattr(user, "display_name", None) or name_of(user),
            "joined_at": int(user.joined_at.timestamp()) if here and user.joined_at else None,
            "muted_until": int(user.timed_out_until.timestamp()) if muted and user.timed_out_until else None,
            "muted": muted,
            "immune": here and self.moderation.is_immune(user, await self.moderation.config()),
            "count": await self.store.count(user.id),
            "running": [_running(item) for item in await self.store.running(user.id)],
            "cases": [_case(case) for case in await self.store.cases(user.id, MAX_HISTORY)],
        }

    @guarded
    @tracked
    async def member(self, request):
        return await self._member(await self._user(_whole_number(request.query.get("id"), "id")))

    @guarded
    async def act(self, request):
        body = await _read_object(request)
        action = body.get("action")
        if not isinstance(action, str) or action not in ACTIONS:
            raise ModerationError("That action does not exist.")
        reason = _text(body, "reason", MAX_REASON)
        if action == "warn" and not reason:
            raise ModerationError("Write what the warning is for.")
        minutes = body.get("minutes")
        if minutes is not None:
            minutes = _whole_number(minutes, "minutes", LONGEST // 60)
        hours = body.get("delete_hours")
        if hours is not None:
            hours = _whole_number(hours, "delete_hours", 168)
        user = await self._user(_whole_number(body.get("id"), "id"))
        message = await self.moderation.act(
            action, user, DASHBOARD, reason,
            seconds=minutes * 60 if minutes and action in ("mute", "ban") else None,
            delete_seconds=(hours or 0) * 3600,
        )
        return {"message": message}

    @guarded
    async def remove(self, request):
        case_id = _whole_number((await _read_object(request)).get("id"), "id")
        return {"message": await self.moderation.remove_case(case_id, DASHBOARD)}

    @guarded
    async def clear(self, request):
        user_id = _whole_number((await _read_object(request)).get("id"), "id")
        return {"message": await self.moderation.forget(user_id, DASHBOARD)}

    # ----------------------------------------------------- filters and settings

    @guarded
    async def test(self, request):
        text = _text(await _read_object(request), "text", MAX_TEXT)
        if not text:
            raise ModerationError("Write a text to test.")
        return {"found": await self.checker.find(text)}

    def _places(self) -> tuple[list, list]:
        """The channels and roles that a list on the page can have."""
        guild = self.moderation.guild
        if guild is None:
            return [], []
        channels = []
        for category, inside in guild.by_category():
            if category is not None:
                channels.append((category.id, f"{category.name} (whole category)"))
            channels += [(channel.id, f"#{channel.name}") for channel in inside]
        roles = [(role.id, f"@{role.name}") for role in sorted(guild.roles, reverse=True) if not role.is_default()]
        return channels, roles

    async def _describe(self) -> dict:
        config = await self.moderation.config()
        channels, roles = self._places()
        lists = {
            "ignored_channels": config.ignored, "immune_roles": config.immune, "unlogged_channels": config.unlogged,
        }

        def texts(values) -> list[str]:
            return [str(value) for value in sorted(values)]

        return {
            **await self.form.describe(),
            "rules": [
                {
                    "id": rule.id, "name": rule.name, "description": rule.description, "keys": rule.keys,
                    "action": config.rule(rule.id).action, "channels": texts(config.rule(rule.id).channels),
                    "roles": texts(config.rule(rule.id).roles),
                }
                for rule in RULES
            ],
            "everywhere": EVERYWHERE,
            "lists": {key: texts(values) for key, values in lists.items()},
            "options": {
                "channels": [{"id": str(item), "name": name} for item, name in channels],
                "roles": [{"id": str(item), "name": name} for item, name in roles],
            },
        }

    @guarded
    async def read_settings(self, request):
        return await self._describe()

    @guarded
    async def save_settings(self, request):
        """Everything is checked before anything is saved."""
        body = await _read_object(request)
        config = await self.moderation.config()
        channels, roles = ({item for item, _ in items} for items in self._places())
        changes = settings_config.check_lists(body.get("lists", {}), config, channels, roles)
        if "rules" in body:
            changes["rules"] = settings_config.check_rules(body["rules"], config, channels, roles)
        await self.form.save(body.get("values", {}))
        for key, value in changes.items():
            await self.settings.set(key, value)
        return await self._describe()


def register_endpoints(plugin):
    form = SettingsForm(plugin)
    endpoints = Endpoints(plugin, form)
    try:
        for method, path, handler in endpoints.routes():
            plugin.ctx.add_endpoint(method, path, handler)
    except PermissionError:
        plugin.log.warning("The dashboard page is off because this plugin's source is not trusted.")
    else:
        form.hide_generated_form()
