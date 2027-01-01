"""What the dashboard page may call, at /api/plugin/sticky/..."""

import functools
import json
import re

from aiohttp import web

from .errors import StickyError
from .service import StickyService

MAX_BODY = 64 * 1024


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise StickyError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise StickyError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise StickyError("The request must be a JSON object.")
    return body


def _channel(body: dict) -> int:
    value = body.get("channel_id")
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,18}|[1-8]\d{18}", value, re.ASCII):
        raise StickyError("Choose a channel.")
    return int(value)


class Endpoints:
    def __init__(self, service: StickyService):
        self.service = service

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("POST", "/save", self.save),
            ("POST", "/turn", self.turn),
            ("POST", "/delete", self.delete),
        )

    async def overview(self, request) -> dict:
        return self.service.overview()

    async def save(self, request) -> dict:
        body = await _read(request)
        if not isinstance(new := body.get("new", False), bool):
            raise StickyError("'new' must be true or false.")
        return await self.service.save(_channel(body), body.get("sticky"), new=new)

    async def turn(self, request) -> dict:
        body = await _read(request)
        return await self.service.turn(_channel(body), body.get("enabled"))

    async def delete(self, request) -> dict:
        return {"channel": await self.service.delete(_channel(await _read(request)))}


def register(plugin, service: StickyService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except StickyError as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Sticky Message page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    try:
        for method, path, handler in Endpoints(service).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Sticky Message page is off, because this plugin's source is not marked as trusted.")
        return False
    return True
