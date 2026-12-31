"""What the dashboard page may call, at /api/plugin/welcome/..."""

import base64
import functools
import json

from aiohttp import web

from . import card, design, font
from .cards import MAX_UPLOADS
from .errors import WelcomeError
from .service import WelcomeService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 32 * 1024
# Doppler refuses to read more than 1 MB at once, so uploads are read in pieces.
MAX_UPLOAD = 3 * 1024 * 1024
MAX_SEARCH = 100
SHOWN_MEMBERS = 25


async def _read(request, limit: int) -> dict:
    raw = bytearray()
    async for piece in request.content.iter_chunked(64 * 1024):
        raw += piece
        if len(raw) > limit:
            raise WelcomeError("The request is too large.", 413)
    try:
        body = json.loads(bytes(raw))
    except (ValueError, RecursionError):
        raise WelcomeError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise WelcomeError("The request must be a JSON object.")
    return body


def _kind(body: dict) -> str:
    if body.get("kind") not in design.KINDS:
        raise WelcomeError("Choose the welcome or the goodbye card.")
    return body["kind"]


def _text(body: dict, key: str, highest: int) -> str:
    value = body.get(key, "")
    if not isinstance(value, str) or len(value) > highest:
        raise WelcomeError(f"'{key}' must be text of up to {highest} characters.")
    return value


def _picture(data: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(data).decode()


class Endpoints:
    def __init__(self, service: WelcomeService, form: SettingsForm):
        self.service, self.cards, self.form = service, service.cards, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/designer", self.designer),
            ("PUT", "/design", self.save),
            ("POST", "/preview", self.preview),
            ("GET", "/members", self.members),
            ("GET", "/backgrounds", self.backgrounds),
            ("POST", "/backgrounds", self.upload),
            ("POST", "/backgrounds/delete", self.delete),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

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
            "layouts": [{"id": key, **layout} for key, layout in design.LAYOUTS.items()],
            "samples": [
                {"id": key, "name": name, "thumbnail": _picture(small[key])} for key, name in card.SAMPLES.items()
            ],
            "uploads": await self._uploads(),
            "fonts": [{"id": key, "name": name} for key, (_, name) in font.FONTS.items()],
            "people": [{"id": key, "name": name} for key, name in card.PEOPLE.items()],
            "limits": {
                "texts": design.MAX_TEXTS, "text": design.MAX_TEXT_LENGTH, "uploads": MAX_UPLOADS,
            },
        }

    async def save(self, request) -> dict:
        body = await _read(request, MAX_BODY)
        kind = _kind(body)
        return {"kind": kind, "design": await self.service.save_design(kind, body.get("design"))}

    async def preview(self, request) -> dict:
        body = await _read(request, MAX_BODY)
        sample = body.get("sample", "mika")
        if not isinstance(sample, str) or sample not in card.PEOPLE:
            raise WelcomeError("Choose one of the offered people.")
        picture, left_out, message = await self.service.preview_design(
            _kind(body), body.get("design"), _text(body, "member", 20), sample, _text(body, "name", 32)
        )
        return {"image": _picture(picture), "left_out": left_out, "message": message}

    async def members(self, request) -> dict:
        search = request.query.get("q", "").strip()
        if len(search) > MAX_SEARCH:
            raise WelcomeError("The search text is too long.")
        found = self.service.find_members(search)
        return {
            "members": [
                {"id": str(member.id), "name": member.display_name, "username": member.name}
                for member in found[:SHOWN_MEMBERS]
            ],
            "more": len(found) > SHOWN_MEMBERS,
        }

    async def backgrounds(self, request) -> dict:
        return {"uploads": await self._uploads()}

    async def upload(self, request) -> dict:
        body = await _read(request, MAX_UPLOAD)
        name = _text(body, "name", 300)
        data = body.get("data")
        try:
            content = base64.b64decode(data, validate=True) if isinstance(data, str) else b""
        except ValueError:
            content = b""
        if not content:
            raise WelcomeError("The picture did not arrive completely.")
        return {"id": await self.service.add_background(name, content), "uploads": await self._uploads()}

    async def delete(self, request) -> dict:
        body = await _read(request, MAX_BODY)
        await self.service.remove_background(_text(body, "id", 32))
        return {"uploads": await self._uploads()}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request, MAX_BODY)).get("values"))
        return {**await self.form.describe(), "problems": len((await self.service.overview())["problems"])}


def register(plugin, service: WelcomeService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (WelcomeError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Welcome page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Welcome page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
