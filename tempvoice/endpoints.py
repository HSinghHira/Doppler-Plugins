"""What the dashboard page may call, at /api/plugin/tempvoice/..."""

import functools
import json

from aiohttp import web

from .errors import VoiceError
from .service import VoiceService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024
HUB_FIELDS = ("name", "user_limit", "bitrate", "locked", "hidden", "most", "source")
ROOM_ACTIONS = {
    "lock": {"locked": True}, "unlock": {"locked": False}, "hide": {"hidden": True}, "show": {"hidden": False},
}


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise VoiceError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise VoiceError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise VoiceError("The request must be a JSON object.")
    return body


def _id(value, label: str) -> int:
    """Discord IDs arrive as strings, because they are too large for JavaScript numbers."""
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 20 and int(value) < 2**63:
        return int(value)
    raise VoiceError(f"{label} is not valid.")


def _flag(value, label: str) -> bool:
    if type(value) is not bool:
        raise VoiceError(f"{label} must be true or false.")
    return value


class Endpoints:
    def __init__(self, service: VoiceService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("POST", "/hub", self.create_hub),
            ("PUT", "/hub", self.save_hub),
            ("POST", "/hub/remove", self.remove_hub),
            ("POST", "/room", self.change_room),
            ("POST", "/forget", self.forget),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    @staticmethod
    def _values(body: dict) -> dict:
        values = {key: body[key] for key in HUB_FIELDS if key in body}
        for key, label in (("category_id", "The category"), ("role_id", "The role")):
            if key in body:
                values[key] = _id(body[key], label)
        return values

    async def create_hub(self, request) -> dict:
        """Create the creator channel itself. `place` is a category, "0" for none or "new"."""
        body = await _read(request)
        place = body.get("place")
        place_id = None if place == "new" else _id(place, "The category")
        hub, name = await self.service.create_hub(body.get("title"), place_id, **self._values(body))
        return {"id": str(hub.channel_id), "channel": name}

    async def save_hub(self, request) -> dict:
        body = await _read(request)
        hub = await self.service.save_hub(_id(body.get("id"), "The channel"), **self._values(body))
        return {"id": str(hub.channel_id)}

    async def remove_hub(self, request) -> dict:
        body = await _read(request)
        await self.service.remove_hub(
            _id(body.get("id"), "The channel"), _flag(body.get("delete_channel", False), "'delete_channel'"))
        return {}

    async def change_room(self, request) -> dict:
        body = await _read(request)
        room_id, action = _id(body.get("id"), "The channel"), body.get("action")
        if action == "delete":
            await self.service.delete(room_id, None)
        elif isinstance(action, str) and action in ROOM_ACTIONS:
            await self.service.close(room_id, None, **ROOM_ACTIONS[action])
        else:
            raise VoiceError("There is no such action.")
        return {}

    async def forget(self, request) -> dict:
        await self.service.forget_everybody()
        return {}

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        return await self.form.describe()


def register(plugin, service: VoiceService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (VoiceError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Temp Voice page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Temp Voice page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
