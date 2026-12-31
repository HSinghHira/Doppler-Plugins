"""What the dashboard page may call, at /api/plugin/levels/..."""

import base64
import functools
import json

import discord
from aiohttp import web

from . import card, design, font
from .cards import MAX_UPLOADS
from .curve import MAX_LEVEL, MAX_XP
from .errors import LevelsError
from .messages import PLACEHOLDERS
from .service import STAFF_PERMISSIONS, LevelsService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 32 * 1024
# Doppler refuses to read more than 1 MB at once, so uploads are read in pieces.
MAX_UPLOAD = 3 * 1024 * 1024
MAX_SEARCH = 100
PER_PAGE = 25
CHANNEL_KINDS = (
    discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel, discord.CategoryChannel,
)


async def _read(request, limit: int = MAX_BODY) -> dict:
    raw = bytearray()
    async for piece in request.content.iter_chunked(64 * 1024):
        raw += piece
        if len(raw) > limit:
            raise LevelsError("The request is too large.", 413)
    try:
        body = json.loads(bytes(raw))
    except (ValueError, RecursionError):
        raise LevelsError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise LevelsError("The request must be a JSON object.")
    return body


def _kind(body: dict) -> str:
    kind = body.get("kind")
    if not isinstance(kind, str) or kind not in design.KINDS:
        raise LevelsError("Choose the rank card or the level-up card.")
    return kind


def _text(body: dict, key: str, highest: int) -> str:
    value = body.get(key, "")
    if not isinstance(value, str) or len(value) > highest:
        raise LevelsError(f"'{key}' must be text of up to {highest} characters.")
    return value


def _number(body: dict, key: str, low: int, high: int) -> int:
    value = body.get(key)
    if type(value) is not int or not low <= value <= high:  # bool is a kind of int in Python.
        raise LevelsError(f"The {key} must be a whole number from {low:,} to {high:,}.")
    return value


def _id(body: dict, key: str = "id") -> int:
    value = body.get(key)
    if not isinstance(value, str) or not (value.isascii() and value.isdecimal()) or int(value[:20]) >= 2**63:
        raise LevelsError(f"'{key}' must be a Discord ID.")
    return int(value[:20])


def _picture(data: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(data).decode()


class Endpoints:
    def __init__(self, service: LevelsService, form: SettingsForm):
        self.service, self.cards, self.form = service, service.cards, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/leaderboard", self.leaderboard),
            ("POST", "/xp", self.change_xp),
            ("POST", "/reset-all", self.reset_all),
            ("POST", "/forget", self.forget),
            ("GET", "/rewards", self.rewards),
            ("POST", "/rewards", self.add_reward),
            ("POST", "/rewards/delete", self.remove_reward),
            ("POST", "/apply", self.apply),
            ("GET", "/excluded", self.excluded),
            ("POST", "/excluded", self.exclude),
            ("POST", "/excluded/delete", self.include),
            ("GET", "/designer", self.designer),
            ("PUT", "/design", self.save),
            ("POST", "/preview", self.preview),
            ("GET", "/members", self.members),
            ("POST", "/backgrounds", self.upload),
            ("POST", "/backgrounds/delete", self.delete),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    # ------------------------------------------------------------ leaderboard

    @staticmethod
    def _search(request) -> str:
        search = request.query.get("q", "").strip()
        if len(search) > MAX_SEARCH:
            raise LevelsError("The search text is too long.")
        return search

    async def leaderboard(self, request) -> dict:
        page = request.query.get("page", "1")
        if not (page.isascii() and page.isdecimal()) or not 1 <= int(page[:7]) <= 1_000_000:
            raise LevelsError("That page does not exist.")
        found = await self.service.leaderboard((int(page[:7]) - 1) * PER_PAGE, PER_PAGE, self._search(request))
        return {**found, "per_page": PER_PAGE, "max_xp": MAX_XP, "gone": await self.service.gone()}

    async def change_xp(self, request) -> dict:
        body = await _read(request)
        action = body.get("action")
        if not isinstance(action, str) or action not in ("give", "remove", "set"):
            raise LevelsError("Choose whether to give, remove or set XP.")
        amount = _number(body, "amount", 0 if action == "set" else 1, MAX_XP)
        return {"member": await self.service.change_xp(self.service.member(str(_id(body))), action, amount)}

    async def reset_all(self, request) -> dict:
        if (await _read(request)).get("confirm") is not True:
            raise LevelsError("This has to be confirmed.")
        await self.service.reset_all()
        return {}

    async def forget(self, request) -> dict:
        return {"forgotten": await self.service.forget_gone()}

    # ---------------------------------------------------------------- rewards

    async def rewards(self, request) -> dict:
        guild, taken = self.service.guild, self.service.rewards
        rows, choices = [], []
        for role_id, level in taken.items():
            role = guild.get_role(role_id) if guild else None
            rows.append({
                "id": str(role_id), "level": level, "name": role.name if role else f"Role {role_id}",
                "color": str(role.color) if role and role.color.value else None,
                "problem": self.service.role_problem(guild, role) if guild else None,
            })
        if guild:
            choices = [
                {"id": str(role.id), "name": role.name} for role in sorted(guild.roles, reverse=True)
                if not role.is_default() and not role.managed and role.id not in taken
                and not any(getattr(role.permissions, attribute) for attribute, _ in STAFF_PERMISSIONS)
            ]
        return {
            "connected": guild is not None, "rewards": rows, "roles": choices, "max_level": MAX_LEVEL,
            "progress": dict(self.service.progress),
        }

    async def add_reward(self, request) -> dict:
        body = await _read(request)
        level, role_id = _number(body, "level", 1, MAX_LEVEL), _id(body)
        guild = self.service.guild
        if guild is None:
            raise LevelsError("The bot is still connecting to Discord. Try again in a moment.", 503)
        await self.service.set_reward(guild.get_role(role_id), level)
        return await self.rewards(request)

    async def remove_reward(self, request) -> dict:
        await self.service.remove_reward(_id(await _read(request)))
        return await self.rewards(request)

    async def apply(self, request) -> dict:
        await self.service.apply_to_all()
        return {"progress": dict(self.service.progress)}

    # --------------------------------------------------------------- excluded

    async def excluded(self, request) -> dict:
        guild, taken = self.service.guild, self.service.excluded
        rows, channels, roles = [], [], []
        for item_id, kind in taken.items():
            item = (guild.get_role(item_id) if kind == "role" else guild.get_channel(item_id)) if guild else None
            rows.append({
                "id": str(item_id), "kind": kind, "name": item.name if item else f"ID {item_id}",
                "category": isinstance(item, discord.CategoryChannel), "missing": guild is not None and item is None,
            })
        if guild:
            for category, inside in guild.by_category():
                if category is not None:
                    channels.append({"id": str(category.id), "name": category.name, "category": True})
                channels += [
                    {"id": str(channel.id), "name": channel.name, "category": False}
                    for channel in inside if isinstance(channel, CHANNEL_KINDS)
                ]
            roles = [
                {"id": str(role.id), "name": role.name} for role in sorted(guild.roles, reverse=True)
                if not role.is_default() and role.id not in taken
            ]
        return {
            "connected": guild is not None, "excluded": rows, "roles": roles,
            "channels": [channel for channel in channels if int(channel["id"]) not in taken],
        }

    async def exclude(self, request) -> dict:
        body = await _read(request)
        if body.get("kind") not in ("channel", "role"):
            raise LevelsError("Choose a channel or a role.")
        await self.service.exclude(body["kind"], _id(body))
        return await self.excluded(request)

    async def include(self, request) -> dict:
        await self.service.include(_id(await _read(request)))
        return await self.excluded(request)

    # ------------------------------------------------------------------ cards

    async def _uploads(self) -> list[dict]:
        return [
            {"id": row["id"], "name": row["name"], "thumbnail": _picture(row["thumbnail"])}
            for row in await self.cards.backgrounds()
        ]

    async def designer(self, request) -> dict:
        small = await self.cards.samples()
        return {
            "width": design.WIDTH, "height": design.HEIGHT,
            "designs": await self.cards.designs(),
            "layouts": {
                kind: [{"id": key, **layout} for key, layout in layouts.items()]
                for kind, layouts in design.LAYOUTS.items()
            },
            "samples": [
                {"id": key, "name": name, "thumbnail": _picture(small[key])} for key, name in card.SAMPLES.items()
            ],
            "uploads": await self._uploads(),
            "fonts": [{"id": key, "name": name} for key, (_, name) in font.FONTS.items()],
            "people": [{"id": key, "name": name} for key, name in card.PEOPLE.items()],
            "placeholders": [f"{{{name}}}" for name in PLACEHOLDERS],
            "limits": {
                "texts": design.MAX_TEXTS, "text": design.MAX_TEXT_LENGTH, "uploads": MAX_UPLOADS,
            },
        }

    async def save(self, request) -> dict:
        body = await _read(request)
        kind = _kind(body)
        return {"kind": kind, "design": await self.service.save_design(kind, body.get("design"))}

    async def preview(self, request) -> dict:
        body = await _read(request)
        sample = body.get("sample", "mika")
        if not isinstance(sample, str) or sample not in card.PEOPLE:
            raise LevelsError("Choose one of the offered people.")
        picture, left_out, message = await self.service.preview_design(
            _kind(body), body.get("design"), _text(body, "member", 20), sample, _text(body, "name", 32)
        )
        return {"image": _picture(picture), "left_out": left_out, "message": message}

    async def members(self, request) -> dict:
        found = self.service.find_members(self._search(request))
        return {
            "members": [
                {"id": str(member.id), "name": member.display_name, "username": member.name}
                for member in found[:PER_PAGE]
            ],
            "more": len(found) > PER_PAGE,
        }

    async def upload(self, request) -> dict:
        body = await _read(request, MAX_UPLOAD)
        name, data = _text(body, "name", 300), body.get("data")
        try:
            content = base64.b64decode(data, validate=True) if isinstance(data, str) else b""
        except ValueError:
            content = b""
        if not content:
            raise LevelsError("The picture did not arrive completely.")
        return {"id": await self.service.add_background(name, content), "uploads": await self._uploads()}

    async def delete(self, request) -> dict:
        await self.service.remove_background(_text(await _read(request), "id", 32))
        return {"uploads": await self._uploads()}

    # --------------------------------------------------------------- settings

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        return {**await self.form.describe(), "problems": len((await self.service.overview())["problems"])}


def register(plugin, service: LevelsService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (LevelsError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Levels page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Levels page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
