"""What the dashboard page may call, at /api/plugin/suggestions/..."""

import functools
import json

from aiohttp import web

from .errors import SuggestionError
from .service import SuggestionService
from .settings_form import SettingsError, SettingsForm

MAX_BODY = 64 * 1024
DASHBOARD = "Dashboard"      # Doppler does not tell plugins who is signed in.


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise SuggestionError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise SuggestionError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise SuggestionError("The request must be a JSON object.")
    return body


def _number(value, name: str = "id", most: int = 18) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > most:
        raise SuggestionError(f"'{name}' must be a number, as text.")
    return int(value)


class Endpoints:
    def __init__(self, service: SuggestionService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/ideas", self.ideas),
            ("POST", "/ideas/decide", self.decide),
            ("POST", "/ideas/issue", self.issue),
            ("POST", "/ideas/post", self.post),
            ("POST", "/ideas/delete", self.delete),
            ("POST", "/panel", self.publish),
            ("POST", "/panel/delete", self.remove_panel),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def ideas(self, request) -> dict:
        query = request.query
        return await self.service.ideas(query.get("filter", "all"), query.get("order", "new"), query.get("search", ""),
                                        _number(query.get("skip", "0"), "skip"))

    async def decide(self, request) -> dict:
        body = await _read(request)
        issue, seen = body.get("issue", False), body.get("seen")
        if not isinstance(issue, bool) or not isinstance(body.get("status"), str) or not isinstance(seen, str):
            raise SuggestionError("'issue' must be true or false, and 'status' and 'seen' must be text.")
        return self.service.describe(await self.service.decide(
            _number(body.get("id")), body["status"], body.get("answer", ""), seen=seen, who=DASHBOARD, issue=issue))

    async def issue(self, request) -> dict:
        return self.service.describe(await self.service.make_issue(_number((await _read(request)).get("id"))))

    async def post(self, request) -> dict:
        await self.service.show_again(_number((await _read(request)).get("id")))
        return {}

    async def delete(self, request) -> dict:
        await self.service.delete(_number((await _read(request)).get("id")))
        return {}

    async def publish(self, request) -> dict:
        body = await _read(request)
        if not body.get("channel_id"):
            raise SuggestionError("Choose a channel.")
        return {"channel": await self.service.publish(
            _number(body["channel_id"], "channel_id", 20),
            **{key: body[key] for key in ("title", "text", "button") if key in body})}

    async def remove_panel(self, request) -> dict:
        await self.service.remove_panel()
        return {}

    async def settings(self, request) -> dict:
        """With the forms of GitHub Issues Writer to choose from, while it can be asked."""
        described = await self.form.describe()
        forms = (await self.service.github.offer())["forms"]
        for field in described["fields"]:
            if field["key"] == "github_form" and forms:
                current = next((name for name in forms if name.lower() == field["value"].strip().lower()), None)
                field |= {"type": "select", "choices": [{"value": name, "label": name} for name in forms]}
                if current is None:
                    field["choices"].insert(0, {
                        "value": field["value"], "label": f"{field['value'] or 'None'} (does not exist)"})
                else:
                    field["value"] = current
        return described

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        return await self.settings(request)


def register(plugin, service: SuggestionService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await service.busy(handler(request))
            except (SuggestionError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Suggestions page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Suggestions page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
