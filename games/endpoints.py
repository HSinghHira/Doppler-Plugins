"""What the dashboard page may call, at /api/plugin/games/..."""

import dataclasses
import functools
import json

import discord
from aiohttp import web

from . import questions
from .access import LIMITS
from .catalog import BETTING, GAMES
from .errors import GameError
from .service import GamesService
from .settings_form import SettingsError, SettingsForm
from .store import SORTS

MAX_BODY = 512 * 1024
PER_PAGE = 25
MAX_CHANNELS = 50


async def _read(request) -> dict:
    raw = await request.content.read(MAX_BODY + 1)
    while raw and len(raw) <= MAX_BODY and (more := await request.content.read(MAX_BODY + 1 - len(raw))):
        raw += more
    if len(raw) > MAX_BODY:
        raise GameError("The request is too large.", 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise GameError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise GameError("The request must be a JSON object.")
    return body


def _id(value) -> int:
    """IDs travel as text, because Discord's are too large for JavaScript."""
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or not 0 < int(value) < 2**63:
        raise GameError("That ID is not valid.")
    return int(value)


def _page(request) -> int:
    page = request.query.get("page", "1")
    if not page.isascii() or not page.isdigit() or not 1 <= int(page) <= 100_000:
        raise GameError("That page does not exist.")
    return (int(page) - 1) * PER_PAGE


def _game(value, among=GAMES) -> str:
    if not isinstance(value, str) or value not in among:
        raise GameError("That game does not exist.", 404)
    return value


class Endpoints:
    def __init__(self, service: GamesService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("POST", "/game", self.change_game),
            ("POST", "/switch", self.switch),
            ("GET", "/standings", self.standings),
            ("POST", "/forget", self.forget),
            ("GET", "/history", self.history),
            ("POST", "/decide", self.decide),
            ("GET", "/questions", self.questions),
            ("POST", "/questions", self.save_question),
            ("POST", "/questions/import", self.import_questions),
            ("POST", "/questions/delete", self.delete_questions),
            ("POST", "/categories", self.categories),
            ("GET", "/places", self.places),
            ("POST", "/places", self.save_places),
            ("POST", "/lobby", self.post_lobby),
            ("POST", "/lobby/delete", self.delete_lobby),
            ("POST", "/rooms", self.save_rooms),
            ("POST", "/rooms/close", self.close_room),
            ("GET", "/counting", self.counting),
            ("POST", "/counting/next", self.count_from),
            ("POST", "/counting/rules", self.counting_rules),
            ("POST", "/counting/take-over", self.take_over),
            ("POST", "/counting/forget", self.forget_counting),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    # ------------------------------------------------------------------ games

    async def overview(self, request) -> dict:
        return await self.service.overview()

    async def change_game(self, request) -> dict:
        body = await _read(request)
        game, on, most = _game(body.get("id")), body.get("on"), body.get("most")
        if on is not None and not isinstance(on, bool):
            raise GameError("A game can only be on or off.")
        if most is not None:
            _game(game, BETTING)
            low, high = LIMITS[f"most_{game}"]
            if type(most) is not int or not low <= most <= high:
                raise GameError(f"The highest bet must be a whole number from {low} to {high:,}.")
        await self.service.change_game(game, on, most)
        return await self.service.overview()

    async def switch(self, request) -> dict:
        """Gambling needs somebody to confirm that it is allowed here."""
        body = await _read(request)
        key, on = body.get("key"), body.get("on")
        if key not in ("gambling", "prizes") or not isinstance(on, bool):
            raise GameError("Say what to turn on or off.")
        if key == "gambling" and on and body.get("adults") is not True:
            raise GameError("Confirm first that everybody on this server is 18 or older.")
        await self.service.switch(key, on)
        return await self.service.overview()

    # ---------------------------------------------------------------- members

    async def standings(self, request) -> dict:
        sort, game = request.query.get("sort", "profit"), request.query.get("game", "")
        if sort not in SORTS:
            raise GameError("The list cannot be sorted like that.")
        search = request.query.get("search", "").strip()[:100]
        return await self.service.standings(sort, _game(game) if game else "", search, _page(request), PER_PAGE)

    async def forget(self, request) -> dict:
        who = (await _read(request)).get("member")
        await self.service.forget_member(None if who == "all" else _id(who))
        return {}

    async def history(self, request) -> dict:
        game, search = request.query.get("game", ""), request.query.get("search", "").strip()[:100]
        return await self.service.history(_game(game) if game else "", search, _page(request), PER_PAGE)

    async def decide(self, request) -> dict:
        body = await _read(request)
        if not isinstance(body.get("pay"), bool):
            raise GameError("Say whether the coins go back.")
        return await self.service.decide(_id(body.get("id")), body["pay"])

    # -------------------------------------------------------------- questions

    async def questions(self, request) -> dict:
        search, start = request.query.get("search", "").strip().casefold()[:100], _page(request)
        rows = [row for row in self.service.own_questions if search in f"{row['question']}\n{row['answer']}".casefold()]
        counts = {}
        for question in questions.built_in():
            counts[question.category] = counts.get(question.category, 0) + 1
        off = (await self.service.config()).no_questions
        return {
            "total": len(rows), "per_page": PER_PAGE, "own": len(self.service.own_questions), "most": questions.MAX_OWN,
            "questions": [{**row, "id": str(row["id"])} for row in rows[start:start + PER_PAGE]],
            "categories": [{"id": key, "name": questions.CATEGORIES[key], "questions": count, "on": key not in off}
                           for key, count in counts.items()],
        }

    async def save_question(self, request) -> dict:
        body = await _read(request)
        question_id = _id(body["id"]) if body.get("id") is not None else 0
        await self.service.save_questions([questions.check(body)], question_id)
        return {}

    async def import_questions(self, request) -> dict:
        return {"added": await self.service.save_questions(questions.read_lines((await _read(request)).get("text")))}

    async def delete_questions(self, request) -> dict:
        chosen = (await _read(request)).get("ids")
        if not isinstance(chosen, list) or not 1 <= len(chosen) <= questions.MAX_OWN:
            raise GameError("Choose the questions to delete.")
        await self.service.delete_questions([_id(one) for one in chosen])
        return {}

    async def categories(self, request) -> dict:
        off = (await _read(request)).get("off")
        if not isinstance(off, list) or not all(
                isinstance(key, str) and key in questions.CATEGORIES and key != "own" for key in off):
            raise GameError("There is no such category.")
        await self.service.settings.set("no_questions", ",".join(sorted(set(off))))
        await self.service.config()
        return {}

    # ------------------------------------------------------------------ where

    async def places(self, request) -> dict:
        guild, config = self.service.guild, await self.service.config()
        channels = [(category.name if category else "", channel) for category, found in guild.by_category()
                    for channel in found if isinstance(channel, discord.TextChannel)] if guild else []
        names = {channel.id: channel.name for _, channel in channels}
        return {
            "connected": guild is not None,
            "choices": [{"id": str(channel.id), "name": channel.name, "group": group} for group, channel in channels],
            "channels": [{"id": str(place), "name": names.get(place, "")} for place in config.channels],
            "lobby": {"channel_id": str(config.lobby_channel_id), "posted": bool(config.lobby_message_id),
                      "channel": names.get(config.lobby_channel_id, "")},
            "rooms": await self.service.rooms.describe(config),
        }

    async def save_places(self, request) -> dict:
        chosen = (await _read(request)).get("channels")
        if not isinstance(chosen, list) or len(chosen) > MAX_CHANNELS:
            raise GameError(f"Choose up to {MAX_CHANNELS} channels.")
        guild, config = self.service.require_guild(), await self.service.config()
        places = list(dict.fromkeys(map(_id, chosen)))
        for place in places:
            # One that was deleted may stay until somebody takes it off the list.
            if place not in config.channels and not isinstance(guild.get_channel(place), discord.TextChannel):
                raise GameError("That channel does not exist or is not a text channel.", 404)
        await self.service.settings.set("channels", ",".join(map(str, places)))
        return await self.places(request)

    async def post_lobby(self, request) -> dict:
        await self.service.lobby.publish(_id((await _read(request)).get("channel")))
        return await self.places(request)

    async def delete_lobby(self, request) -> dict:
        await self.service.lobby.remove()
        return await self.places(request)

    async def save_rooms(self, request) -> dict:
        body, config = await _read(request), await self.service.config()
        on, category, name = body.get("on"), body.get("category_id"), body.get("name")
        if not isinstance(on, bool):
            raise GameError("Game rooms can only be on or off.")
        for key, what in (("hours", "The time until a room closes"), ("most", "The number of rooms")):
            low, high = LIMITS[f"room_{key}"]
            if type(body.get(key)) is not int or not low <= body[key] <= high:
                raise GameError(f"{what} must be a whole number from {low} to {high}{' hours' * (key == 'hours')}.")
        if not isinstance(name, str) or "{name}" not in name or len(name) > 50 or not name.isprintable():
            raise GameError("The name needs {name} in it, which stands for the member, and at most 50 characters.")
        chosen = 0 if category == "0" else _id(category)
        # One that was deleted may stay until somebody chooses another.
        if chosen and chosen != config.room_category_id and not isinstance(
                self.service.require_guild().get_channel(chosen), discord.CategoryChannel):
            raise GameError("That category does not exist.", 404)
        for key, value in (("rooms", on), ("room_category_id", chosen), ("room_hours", body["hours"]),
                           ("room_most", body["most"]), ("room_name", name.strip())):
            await self.service.settings.set(key, value)
        return await self.places(request)

    async def close_room(self, request) -> dict:
        await self.service.rooms.close(_id((await _read(request)).get("id")))
        return await self.places(request)

    # --------------------------------------------------------------- counting

    async def counting(self, request) -> dict:
        return await self.service.counting.overview()

    async def count_from(self, request) -> dict:
        told = await self.service.counting.set_next((await _read(request)).get("next"))
        return {"told": told, **await self.service.counting.overview()}

    async def counting_rules(self, request) -> dict:
        return {"channel": await self.service.counting.post_rules()}

    async def take_over(self, request) -> dict:
        return await self.service.counting.take_over()

    async def forget_counting(self, request) -> dict:
        await self.service.counting.forget()
        return await self.service.counting.overview()

    # --------------------------------------------------------------- settings

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        await self.service.config()
        return await self.form.describe()


def register(plugin, service: GamesService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (GameError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Games page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Games page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    for key in [key for key in form.fields if key.startswith(("on_", "most_")) or key in ("gambling", "prizes")]:
        del form.fields[key]    # The Games tab changes them.
    # These are in the Lobby tab. The form does not know categories, so it did not hide that one.
    for key in [key for key in form.fields if key.startswith("room")]:
        del form.fields[key]
    schema = plugin.settings._schema
    schema["room_category_id"] = dataclasses.replace(schema["room_category_id"], hidden=True)
    return True
