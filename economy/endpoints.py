"""What the dashboard page may call, at /api/plugin/economy/..."""

import functools
import json

import discord
from aiohttp import web

from .access import MAX_COINS, out_of_reach
from .errors import ShopError
from .income import BOOST, MAX_ACTIVITIES, MAX_HOURS, MAX_ROLES
from .item_form import EFFECTS, MAX_EFFECTS, MAX_NUMBER, WITH_ROLE
from .items import MAX_GOODS
from .replies import MAX_LENGTH, MAX_REPLIES
from .service import FILTERS, SORTS, EconomyService
from .settings_form import SettingsError, SettingsForm
from .shop import MAX_DAYS, MAX_DESCRIPTION, MAX_ITEMS, MAX_PLACES

MAX_BODY = 160 * 1024  # 100 replies of 300 characters, which can take four bytes each.
MAX_SEARCH = 100
PER_PAGE = 25
CHANNEL_KINDS = (
    discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel, discord.CategoryChannel,
)


async def _read(request) -> dict:
    raw = bytearray()
    async for piece in request.content.iter_chunked(MAX_BODY):
        raw += piece
        if len(raw) > MAX_BODY:
            raise ShopError("The request is too large.", 413)
    try:
        body = json.loads(bytes(raw))
    except (ValueError, RecursionError):
        raise ShopError("The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise ShopError("The request must be a JSON object.")
    return body


def _number(body: dict, key: str, low: int, high: int) -> int:
    value = body.get(key)
    if type(value) is not int or not low <= value <= high:  # bool is a kind of int in Python.
        raise ShopError(f"The {key} must be a whole number from {low:,} to {high:,}.")
    return value


def _id(value) -> int:
    if not isinstance(value, str) or not (value.isascii() and value.isdecimal()) or len(value) > 20 \
            or not 0 < int(value) < 2**63:
        raise ShopError("That is not a valid ID.")
    return int(value)


def _offset(request) -> int:
    page = request.query.get("page", "1")
    if not (page.isascii() and page.isdecimal()) or len(page) > 7 or int(page) < 1:
        raise ShopError("That page does not exist.")
    return (int(page) - 1) * PER_PAGE


def _search(request) -> str:
    search = request.query.get("q", "").strip()
    if len(search) > MAX_SEARCH:
        raise ShopError("The search text is too long.")
    return search


class Endpoints:
    def __init__(self, service: EconomyService, form: SettingsForm):
        self.service, self.form = service, form

    def routes(self):
        return (
            ("GET", "/overview", self.overview),
            ("GET", "/members", self.members),
            ("POST", "/coins", self.change),
            ("POST", "/coins/role", self.change_role),
            ("POST", "/reset", self.reset),
            ("POST", "/forget", self.forget),
            ("GET", "/inventory", self.inventory),
            ("POST", "/inventory", self.hand_out),
            ("GET", "/shop", self.shop),
            ("POST", "/shop", self.put_item),
            ("POST", "/shop/delete", self.remove_item),
            ("GET", "/items", self.items),
            ("POST", "/items", self.put_good),
            ("POST", "/items/delete", self.remove_good),
            ("GET", "/requests", self.requests),
            ("POST", "/requests/close", self.close_request),
            ("GET", "/earning", self.earning),
            ("POST", "/activities", self.put_activity),
            ("POST", "/activities/delete", self.remove_activity),
            ("POST", "/incomes", self.set_income),
            ("POST", "/incomes/delete", self.remove_income),
            ("POST", "/boosts", self.set_boost),
            ("POST", "/boosts/delete", self.remove_boost),
            ("GET", "/statistics", self.statistics),
            ("GET", "/purchases", self.purchases),
            ("POST", "/purchases/end", self.end_purchase),
            ("GET", "/history", self.history),
            ("GET", "/excluded", self.excluded),
            ("POST", "/excluded", self.exclude),
            ("POST", "/excluded/delete", self.include),
            ("GET", "/settings", self.settings),
            ("PUT", "/settings", self.save_settings),
        )

    async def overview(self, request) -> dict:
        return await self.service.overview()

    # ---------------------------------------------------------------- members

    async def members(self, request) -> dict:
        sort = request.query.get("sort", "total")
        if sort not in SORTS:
            raise ShopError("That choice does not exist.")
        found = await self.service.leaderboard(_offset(request), PER_PAGE, _search(request), sort)
        guild = self.service.require_guild()
        return {
            **found, "per_page": PER_PAGE, "max_coins": MAX_COINS,
            "roles": [{"id": str(role.id), "name": role.name.removeprefix("@")}
                      for role in sorted(guild.roles, reverse=True) if not role.managed],
        }

    async def change(self, request) -> dict:
        body = await _read(request)
        action, bank = body.get("action"), body.get("bank", False)
        if not isinstance(action, str) or action not in ("give", "take", "set") or not isinstance(bank, bool):
            raise ShopError("Choose whether to give, take or set coins.")
        amount = _number(body, "amount", 0 if action == "set" else 1, MAX_COINS)
        member = self.service.member(_id(body.get("id")))
        return {"balance": await self.service.change(member, action, amount, bank=bank)}

    async def change_role(self, request) -> dict:
        body = await _read(request)
        if body.get("action") not in ("give", "take"):
            raise ShopError("Choose whether to give or take coins.")
        return await self.service.change_role(
            _id(body.get("id")), body["action"], _number(body, "amount", 1, MAX_COINS)
        )

    async def reset(self, request) -> dict:
        body = await _read(request)
        if body.get("confirm") is not True or not isinstance(body.get("items", False), bool):
            raise ShopError("This has to be confirmed.")
        await self.service.reset_all(body.get("items", False))
        return {}

    async def forget(self, request) -> dict:
        return {"forgotten": await self.service.forget_gone()}

    async def _items_of(self, member) -> dict:
        owned = await self.service.items.inventory(member)
        return {
            "items": [{"id": good["id"], "name": good["name"], "icon": good["icon"], "number": number}
                      for good, number in owned],
            "choices": [{"id": good["id"], "name": good["name"]} for good in self.service.items.goods.values()],
            "max_number": MAX_NUMBER,
        }

    async def inventory(self, request) -> dict:
        return await self._items_of(self.service.member(_id(request.query.get("id"))))

    async def hand_out(self, request) -> dict:
        body = await _read(request)
        member = self.service.member(_id(body.get("id")))
        number = _number(body, "number", -MAX_NUMBER, MAX_NUMBER)
        await self.service.items.hand_out(member, _number(body, "item_id", 1, 2**53), number)
        return await self._items_of(member)

    # ------------------------------------------------------------------- shop

    async def shop(self, request) -> dict:
        guild, taken, config = self.service.guild, self.service.shop.items, await self.service.config()
        rows, choices = [], []
        for role_id, item in taken.items():
            role = guild.get_role(role_id) if guild else None
            problem = (config.unfit(role) or out_of_reach(guild, role)) if guild else None
            rows.append({
                **item, "role_id": str(role_id), "name": role.name if role else f"Role {role_id}",
                "color": str(role.color) if role and role.color.value else None, "problem": problem,
                "holders": await self.service.store.holders(role_id),
            })
        if guild:
            choices = [
                {"id": str(role.id), "name": role.name} for role in sorted(guild.roles, reverse=True)
                if role.id not in taken and not config.unfit(role)
            ]
        return {
            "connected": guild is not None, "items": rows, "roles": choices, "max_items": MAX_ITEMS,
            "max_price": MAX_COINS, "max_days": MAX_DAYS, "max_places": MAX_PLACES,
            "max_description": MAX_DESCRIPTION,
        }

    async def put_item(self, request) -> dict:
        body = await _read(request)
        role_id, price = _id(body.get("id")), _number(body, "price", 1, MAX_COINS)
        days, places = _number(body, "days", 0, MAX_DAYS), _number(body, "places", 0, MAX_PLACES)
        description = body.get("description", "")
        if not isinstance(description, str):
            raise ShopError("The description must be text.")
        role = self.service.require_guild().get_role(role_id)
        await self.service.shop.put(role, price, description, days, places)
        return await self.shop(request)

    async def remove_item(self, request) -> dict:
        await self.service.shop.remove(_id((await _read(request)).get("id")))
        return await self.shop(request)

    # ------------------------------------------------------------------ items

    def _roles(self, fits) -> list[dict]:
        guild = self.service.guild
        return [{"id": str(role.id), "name": role.name} for role in sorted(guild.roles, reverse=True) if fits(role)] \
            if guild else []

    async def items(self, request) -> dict:
        config, owners = await self.service.config(), await self.service.store.owner_counts()
        goods = []
        for good in self.service.items.goods.values():
            effects = [{**effect, **({"role_id": str(effect["role_id"])} if "role_id" in effect else {})}
                       for effect in good["effects"]]
            goods.append({**good, "effects": effects, "need_role_id": str(good["need_role_id"]),
                          "owners": owners.get(good["id"], 0)})
        return {
            "connected": self.service.guild is not None, "goods": goods, "max_goods": MAX_GOODS,
            "max_effects": MAX_EFFECTS, "max_price": MAX_COINS, "max_number": MAX_NUMBER,
            "roles": self._roles(lambda role: not config.unfit(role)),
            "need_roles": self._roles(lambda role: not role.is_default()),
            "effects": {
                kind: {"role": kind in WITH_ROLE, "numbers": {key: list(limits) for key, limits in keys.items()}}
                for kind, keys in EFFECTS.items()
            },
        }

    async def put_good(self, request) -> dict:
        body = await _read(request)
        if body.get("id"):
            _number(body, "id", 1, 2**53)
        await self.service.items.put(body)
        return await self.items(request)

    async def remove_good(self, request) -> dict:
        await self.service.items.remove(_number(await _read(request), "id", 1, 2**53))
        return await self.items(request)

    async def requests(self, request) -> dict:
        total, rows = await self.service.store.requests(request.query.get("done") == "1", _offset(request), PER_PAGE)
        return {
            "total": total, "per_page": PER_PAGE,
            "requests": [{"id": row["id"], "member": self.service.describe(row["user_id"]), "name": row["name"],
                          "note": row["note"], "at": row["at"], "done_at": row["done_at"]} for row in rows],
        }

    async def close_request(self, request) -> dict:
        body = await _read(request)
        if not isinstance(body.get("give_back"), bool):
            raise ShopError("Choose whether to give the item back.")
        number = _number(body, "id", 1, 2**53)
        outcome = await self.service.items.close(number, body["give_back"])
        await self.service.items.tidy(number, f"{outcome} · Dashboard")
        return {}

    # ---------------------------------------------------------------- earning

    async def earning(self, request) -> dict:
        income, guild = self.service.income, self.service.guild

        def rows(among: dict, values) -> list[dict]:
            found = []
            for role_id, value in among.items():
                role = guild.get_role(role_id) if guild else None
                found.append({"id": str(role_id), "name": role.name if role else f"Role {role_id}",
                              "missing": guild is not None and role is None, **values(value)})
            return found

        return {
            "connected": guild is not None, "activities": list(income.activities.values()),
            "incomes": rows(income.incomes, dict), "boosts": rows(income.boosts, lambda value: {"percent": value}),
            "roles": self._roles(lambda role: not role.is_default()), "max_activities": MAX_ACTIVITIES,
            "max_roles": MAX_ROLES, "max_coins": MAX_COINS, "max_hours": MAX_HOURS, "boost": list(BOOST),
            "max_replies": MAX_REPLIES, "max_length": MAX_LENGTH,
            "automatic": (await self.service.config()).income_auto,
        }

    async def put_activity(self, request) -> dict:
        body = await _read(request)
        if body.get("id"):
            _number(body, "id", 1, 2**53)
        await self.service.income.put(body)
        return await self.earning(request)

    async def remove_activity(self, request) -> dict:
        await self.service.income.remove(_number(await _read(request), "id", 1, 2**53))
        return await self.earning(request)

    async def set_income(self, request) -> dict:
        body = await _read(request)
        await self.service.income.set_income(
            _id(body.get("id")), _number(body, "amount", 1, MAX_COINS), _number(body, "hours", 1, MAX_HOURS)
        )
        return await self.earning(request)

    async def remove_income(self, request) -> dict:
        await self.service.income.forget_role("incomes", _id((await _read(request)).get("id")))
        return await self.earning(request)

    async def set_boost(self, request) -> dict:
        body = await _read(request)
        await self.service.income.set_boost(_id(body.get("id")), _number(body, "percent", *BOOST))
        return await self.earning(request)

    async def remove_boost(self, request) -> dict:
        await self.service.income.forget_role("boosts", _id((await _read(request)).get("id")))
        return await self.earning(request)

    async def statistics(self, request) -> dict:
        return await self.service.statistics()

    # -------------------------------------------------------------- purchases

    async def purchases(self, request) -> dict:
        found = await self.service.purchases(_offset(request), PER_PAGE, _search(request))
        return {**found, "per_page": PER_PAGE}

    async def end_purchase(self, request) -> dict:
        body = await _read(request)
        if not isinstance(body.get("refund"), bool):
            raise ShopError("Choose whether to give the coins back.")
        await self.service.shop.end(_id(body.get("id")), body["refund"])
        return {}

    async def history(self, request) -> dict:
        show, member = request.query.get("show", "all"), request.query.get("member")
        if show not in FILTERS:
            raise ShopError("That choice does not exist.")
        found = await self.service.history(show, _id(member) if member else 0, _offset(request), PER_PAGE)
        return {**found, "per_page": PER_PAGE}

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
                channels += [
                    {"id": str(channel.id), "name": channel.name,
                     "category": isinstance(channel, discord.CategoryChannel)}
                    for channel in ([category] if category else []) + list(inside)
                    if isinstance(channel, CHANNEL_KINDS) and channel.id not in taken
                ]
            roles = [
                {"id": str(role.id), "name": role.name} for role in sorted(guild.roles, reverse=True)
                if not role.is_default() and role.id not in taken
            ]
        return {"connected": guild is not None, "excluded": rows, "roles": roles, "channels": channels}

    async def exclude(self, request) -> dict:
        body = await _read(request)
        if body.get("kind") not in ("channel", "role"):
            raise ShopError("Choose a channel or a role.")
        await self.service.exclude(body["kind"], _id(body.get("id")))
        return await self.excluded(request)

    async def include(self, request) -> dict:
        await self.service.include(_id((await _read(request)).get("id")))
        return await self.excluded(request)

    # --------------------------------------------------------------- settings

    async def settings(self, request) -> dict:
        return await self.form.describe()

    async def save_settings(self, request) -> dict:
        await self.form.save((await _read(request)).get("values"))
        return await self.form.describe()


def register(plugin, service: EconomyService) -> bool:
    """Whether the page can work. Without trust, everything in Discord still does."""

    def guarded(handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except (ShopError, SettingsError) as error:
                return web.json_response({"message": error.message}, status=error.status)
            except Exception:
                plugin.log.exception("A request from the Economy page failed.")
                return web.json_response(
                    {"message": "Something went wrong. The details are in the bot's log."}, status=500
                )

        return answer

    form = SettingsForm(plugin)
    try:
        for method, path, handler in Endpoints(service, form).routes():
            plugin.ctx.add_endpoint(method, path, guarded(handler))
    except PermissionError:
        plugin.log.warning("The Economy page is off, because this plugin's source is not marked as trusted.")
        return False
    form.hide_generated_form()
    return True
