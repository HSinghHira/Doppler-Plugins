"""Items: selling them, what members own, using and trading them, and requests to staff."""

import asyncio
import random
import time

import discord

from dopplerbot.plugins.api import InsufficientFunds

from .access import has_role, out_of_reach
from .errors import ShopError
from .guard import operation
from .item_form import MAX_NUMBER, check, explain
from .money import plain
from .shop import UNREACHABLE

MAX_GOODS = 100
PREFIX = "economy:request:"


class RequestButtons(discord.ui.View):
    """Only draws the buttons. The cog answers them by their custom ID, also after a restart."""

    def __init__(self, request_id: int):
        super().__init__(timeout=None)
        for label, action, style in (("Done", "done", discord.ButtonStyle.success),
                                     ("Give the item back", "refuse", discord.ButtonStyle.secondary)):
            self.add_item(discord.ui.Button(label=label, style=style, custom_id=f"{PREFIX}{action}:{request_id}"))


class Items:
    def __init__(self, service):
        self.service, self.store, self.economy, self.shop = service, service.store, service.economy, service.shop
        self.log = service.log
        self.goods: dict[int, dict] = {}
        self._selling = asyncio.Lock()

    async def start(self):
        self.goods = await self.store.goods()

    # ------------------------------------------------------------------ staff

    def problems(self, guild, config) -> list[str]:
        found = []
        for good in self.goods.values():
            for effect in good["effects"]:
                if "role_id" in effect:
                    role = guild.get_role(effect["role_id"])
                    problem = "its role no longer exists." if role is None else \
                        config.unfit(role) or out_of_reach(guild, role)
                    if problem:
                        found.append(f"Item {good['name']}: {problem}")
            if good["need_role_id"] and guild.get_role(good["need_role_id"]) is None:
                found.append(f"Item {good['name']}: the role members need no longer exists, so nobody can buy it.")
        if any(effect["kind"] == "request" for good in self.goods.values() for effect in good["effects"]) \
                and config.request_channel_id:
            found.append(self.service.channel_problem(guild, config.request_channel_id, "requests"))
        return [problem for problem in found if problem]

    def find(self, text: str) -> dict:
        """An item by ID or name, as somebody typed it."""
        wanted = text.strip().casefold()
        for good in self.goods.values():
            if wanted in (str(good["id"]), good["name"].casefold()):
                return good
        raise ShopError("There is no such item.", 404)

    def get(self, item_id: int) -> dict:
        if item_id not in self.goods:
            raise ShopError("That item no longer exists.", 404)
        return self.goods[item_id]

    @operation
    async def put(self, raw: dict) -> int:
        """Add an item, or change the one with this ID. Members keep what they have."""
        guild, config = self.service.require_guild(), await self.service.config()
        item_id = raw.get("id") or 0
        if item_id:
            self.get(item_id)
        elif len(self.goods) >= MAX_GOODS:
            raise ShopError(f"There can be up to {MAX_GOODS} items.")
        good = check(raw, guild, config, self.goods)
        if any(other["name"].casefold() == good["name"].casefold() and other["id"] != item_id
               for other in self.goods.values()):
            raise ShopError("There is already an item with this name.")
        async with self._selling:
            item_id = await self.store.save_good({**good, "id": item_id})
            self.goods = await self.store.goods()
        return item_id

    @operation
    async def remove(self, item_id: int):
        """Delete an item, also from everybody who has it."""
        good = self.get(item_id)
        for other in self.goods.values():
            if any(effect.get("item_id") == item_id for effect in other["effects"]) and other["id"] != item_id:
                raise ShopError(f"{other['name']} contains this item. Change that first.")
        async with self._selling:
            await self.store.remove_good(item_id)
            self.goods = await self.store.goods()
        await self.store.record("item_deleted", 0, 0, good["name"])

    @operation
    async def hand_out(self, member, item_id: int, number: int, by: int = 0) -> int:
        """Staff give items, or take them with a negative number. Returns how many the member has then."""
        good = self.get(item_id)
        if member.bot:
            raise ShopError("Bots have no items.")
        async with self.service.lock(member.id):
            have, _ = await self.store.owned(member.id, item_id)
            if have + number < 0:
                raise ShopError(f"They only have {have:,} of these.")
            if have + number > MAX_NUMBER:
                raise ShopError(f"Nobody can have more than {MAX_NUMBER:,} of these.")
            await self.store.atomic(*self._move(member.id, item_id, number))
        await self.store.record("staff_item", member.id, 0, f"{number:+,} × {good['name']}", by)
        return have + number

    @staticmethod
    def _move(user_id: int, item_id: int, number: int) -> list[tuple]:
        return [
            ("INSERT OR IGNORE INTO inventory (user_id, item_id, number) VALUES (?, ?, 0)", user_id, item_id),
            ("UPDATE inventory SET number = number + ? WHERE user_id = ? AND item_id = ?", number, user_id, item_id),
        ]

    # ------------------------------------------------------------------ looking

    @operation
    async def inventory(self, member) -> list[tuple[dict, int]]:
        owned = await self.store.inventory(member.id)
        return [(good, owned[item_id]) for item_id, good in self.goods.items() if item_id in owned]

    def describe(self, good: dict, currency) -> list[str]:
        """What a member should know about an item, line by line."""
        lines = [f"Costs {currency.text(good['price'])}." if good["listed"] else "Not for sale."]
        if good["sell_price"]:
            lines.append(f"The shop takes it back for {currency.text(good['sell_price'])}.")
        if good["stock"] >= 0:
            lines.append(f"{good['stock']:,} left." if good["stock"] else "Sold out.")
        if good["most"]:
            lines.append(f"You can have {good['most']:,} at most.")
        if good["need_role_id"]:
            lines.append(f"Only for members with <@&{good['need_role_id']}>.")
        if good["effects"]:
            when = "When you buy it, it" if good["instant"] else "When you use it, it"
            lines += [f"{when} {explain(effect, self.goods, currency)}." for effect in good["effects"]]
        if good["reusable"]:
            lines.append("You keep it after using it.")
        if not good["tradable"]:
            lines.append("You cannot pass it on.")
        return lines

    # ------------------------------------------------------------------ buying

    def may_buy(self, member, good: dict) -> bool:
        return not good["need_role_id"] or has_role(member, good["need_role_id"])

    @operation
    async def buy(self, member, item_id: int, price: int, number: int = 1) -> dict:
        """The price is what the member saw, so that nobody pays more than they agreed to."""
        config = await self.service.config()
        async with self.service.lock(member.id):
            self.shop.check_open(member, config)
            async with self._selling:
                good = self.goods.get(item_id)
                if good is None or not good["listed"]:
                    raise ShopError("This item is no longer for sale.")
                if good["price"] != price:
                    raise ShopError("The price has just changed. Open the shop again to see the new one.")
                if not self.may_buy(member, good):
                    raise ShopError(f"Only members with <@&{good['need_role_id']}> can buy this.")
                if good["instant"]:
                    if number != 1:
                        raise ShopError("This is used right away, so buy them one by one.")
                    await self._check_use(member, good, 1, config)
                if 0 <= good["stock"] < number:
                    raise ShopError(f"Only {good['stock']:,} left." if good["stock"] else "This item is sold out.")
                have, _ = await self.store.owned(member.id, item_id)
                if have + number > (good["most"] or MAX_NUMBER):
                    raise ShopError(f"You can have {good['most'] or MAX_NUMBER:,} of these at most.")
                cost, limited = price * number, number if good["stock"] >= 0 else 0
                # Written down together with the stock, so that a crash cannot lose either.
                note = await self.store.begin(member.id, cost, item_id, number)
                if limited:
                    await self._stock(item_id, -limited, ("UPDATE pending SET from_stock = ? WHERE id = ?",
                                                         limited, note))
            try:
                await self.economy.take(member, cost)
            except InsufficientFunds:
                async with self._selling:
                    await self._stock(item_id, limited, ("DELETE FROM pending WHERE id = ?", note))
                currency = await self.service.currency()
                missing = cost - await self.economy.balance(member)
                raise ShopError(
                    f"You need {currency.text(missing)} more in your wallet." if missing > 0 else
                    "You do not have enough."
                ) from None
            await self.store.atomic(*self._move(member.id, item_id, number), ("DELETE FROM pending WHERE id = ?", note))
            await self.store.count_flow("items", -cost)
            await self.store.record("item_buy", member.id, -cost, f"{number:,} × {good['name']}")
            used = None
            if good["instant"]:
                try:
                    used = await self._use(member, good, 1, "", config)
                except ShopError as error:
                    used = {"lines": [f"⚠️ {error.message} It is in your inventory. Use it later."], "reply": ""}
        return {"good": good, "number": number, "balance": await self.economy.balance(member), "used": used}

    async def _stock(self, item_id: int, by: int, *steps: tuple):
        """Change how many are left. Unlimited ones stay unlimited."""
        await self.store.atomic(
            ("UPDATE goods SET stock = stock + ? WHERE id = ? AND stock >= 0", by, item_id), *steps
        )
        self.goods = await self.store.goods()

    @operation
    async def sell_back(self, member, item_id: int, number: int) -> dict:
        config, good = await self.service.config(), self.get(item_id)
        self.service.check_takes_part(member, config)
        if not good["sell_price"]:
            raise ShopError("The shop does not take this back.")
        value = good["sell_price"] * number
        async with self.service.lock(member.id):
            have, _ = await self.store.owned(member.id, item_id)
            if have < number:
                raise ShopError(f"You only have {have:,} of these." if have else "You do not have this item.")
            room = await self.service.purse.room(member, config)
            if room is not None and room < value:
                raise ShopError("You cannot carry that many coins.")
            note = await self.store.begin(member.id, value, item_id, number)
            async with self._selling:
                await self._stock(item_id, number, *self._move(member.id, item_id, -number))
            await self.economy.add(member, value)
            await self.store.atomic(("DELETE FROM pending WHERE id = ?", note))
            await self.store.count_flow("items", value)
            await self.store.record("item_back", member.id, value, f"{number:,} × {good['name']}")
        return {"good": good, "value": value}

    # ----------------------------------------------------------------- trading

    @operation
    async def check_offer(self, seller, buyer, item_id: int, number: int) -> dict:
        """Whether an offer makes sense. Checked again when the other member accepts."""
        config, good = await self.service.config(), self.get(item_id)
        self._check_trade(seller, buyer, good, config)
        have, _ = await self.store.owned(seller.id, item_id)
        if have < number:
            raise ShopError(f"You only have {have:,} of these." if have else "You do not have this item.")
        return good

    def _check_trade(self, seller, buyer, good: dict, config):
        self.service.check_takes_part(seller, config)
        if not good["tradable"]:
            raise ShopError("This item cannot be passed on.")
        if buyer.bot or buyer.id == seller.id:
            raise ShopError("Choose another member. Bots have no items." if buyer.bot else "You already have it.")
        if not config.takes_part(buyer) or config.shop_waits(self.service.bot):
            raise ShopError("This member does not take part yet.")

    @operation
    async def trade(self, seller, buyer, item_id: int, number: int, price: int):
        """Move an item, and the coins for it if it is no gift."""
        config, good = await self.service.config(), self.get(item_id)
        self._check_trade(seller, buyer, good, config)
        async with self.service.both_locks(seller.id, buyer.id):
            if (await self.store.owned(seller.id, item_id))[0] < number:
                raise ShopError("The item is no longer there.")
            have, _ = await self.store.owned(buyer.id, item_id)
            if have + number > (good["most"] or MAX_NUMBER):
                raise ShopError(f"You can have {good['most'] or MAX_NUMBER:,} of these at most.")
            room = await self.service.purse.room(seller, config)
            if price and room is not None and room < price:
                raise ShopError("The seller cannot carry that many coins.")
            if price:
                try:
                    await self.economy.transfer(buyer, seller, price)
                except InsufficientFunds:
                    raise ShopError("You do not have enough in your wallet.") from None
            try:
                await self.store.atomic(
                    *self._move(seller.id, item_id, -number), *self._move(buyer.id, item_id, number)
                )
            except Exception:
                if price:
                    await self.economy.transfer(seller, buyer, price)
                raise
            await self.store.record("trade", seller.id, price, f"{number:,} × {good['name']}", buyer.id)

    # ------------------------------------------------------------------- using

    @operation
    async def use(self, member, item_id: int, number: int = 1, note: str = "") -> dict:
        config, good = await self.service.config(), self.get(item_id)
        async with self.service.lock(member.id):
            self.shop.check_open(member, config)
            have, used_at = await self.store.owned(member.id, item_id)
            if have < number:
                raise ShopError(f"You only have {have:,} of these." if have else "You do not have this item.")
            again = used_at + good["use_wait"] * 60
            if used_at <= time.time() < again:
                raise ShopError(f"You can use this again <t:{again}:R>.")
            await self._check_use(member, good, number, config)
            return await self._use(member, good, number, note, config)

    async def _check_use(self, member, good: dict, number: int, config):
        """Find out what is in the way before anything is used up."""
        if not good["effects"] and not good["reply"]:
            raise ShopError("This item is just nice to have. It does nothing when used.")
        kinds = {effect["kind"] for effect in good["effects"]}
        if number > 1 and (good["reusable"] or good["use_wait"] or kinds & {"role", "take_role", "request"}):
            raise ShopError("Use these one by one.")
        for effect in good["effects"]:
            if effect["kind"] == "boost":
                percent, until = await self.store.effect(member.id, "boost")
                if percent and percent != effect["percent"]:
                    raise ShopError(f"You still earn {percent}% until <t:{until}:f>. Use this afterwards.")
            if "role_id" not in effect:
                continue
            role = member.guild.get_role(effect["role_id"])
            if config.unfit(role) or out_of_reach(member.guild, role):
                raise ShopError("The bot cannot change the role right now. Tell staff.")
            if effect["kind"] == "role" and effect["chance"] == 100 and has_role(member, role.id):
                timed = [row for row in await self.store.bought(member.id, role.id) if row["expires_at"]]
                if not (timed and effect["days"]):
                    raise ShopError(f"You already have {role.mention}.")

    async def _use(self, member, good: dict, number: int, note: str, config) -> dict:
        now = int(time.time())
        gone = 0 if good["reusable"] else number
        await self.store.atomic(
            *self._move(member.id, good["id"], -gone),
            ("UPDATE inventory SET used_at = ? WHERE user_id = ? AND item_id = ?", now, member.id, good["id"]),
        )
        # Roles go first: Discord can refuse them, and then the item comes back untouched.
        effects = sorted(good["effects"], key=lambda effect: "role_id" not in effect)
        currency, lines, started = await self.service.currency(), [], False
        for effect in effects * number:
            if random.randint(1, 100) > effect["chance"]:  # noqa: S311
                continue
            try:
                line = await self._apply(member, good, effect, note, config, currency)
            except ShopError:
                if not started:
                    await self.store.atomic(
                        *self._move(member.id, good["id"], gone),
                        ("UPDATE inventory SET used_at = 0 WHERE user_id = ? AND item_id = ?", member.id, good["id"]),
                    )
                    raise
                line = "The bot could not change one of the roles. Tell staff."
            started = True
            if line:
                lines.append(line)
        await self.store.record("use", member.id, 0, f"{number:,} × {good['name']}")
        reply = good["reply"].replace("{item}", good["name"]).replace("{name}", plain(member.display_name))
        if not lines and not reply:
            lines = ["Nothing happened this time."]
        return {"good": good, "lines": lines, "reply": reply}

    async def _apply(self, member, good: dict, effect: dict, note: str, config, currency) -> str:
        """Returns what the member gets to read."""
        kind, now = effect["kind"], int(time.time())
        if kind == "role":
            role = member.guild.get_role(effect["role_id"])
            until = await self.shop.grant(member, role, effect["days"], config)
            return f"You have {role.mention}" + (f" until <t:{until}:f>." if until else ".")
        if kind == "take_role":
            role = member.guild.get_role(effect["role_id"])
            await self.shop.take(member, role)
            for row in await self.store.bought(member.id, role.id):
                await self.store.end(row["id"])
            return f"{role.mention} is gone."
        if kind == "coins":
            amount = random.randint(effect["low"], effect["high"])  # noqa: S311
            amount = await self.service.purse.credit(member, amount, "items", config)
            return f"You found {currency.text(amount)}."
        if kind == "item":
            inside = self.goods.get(effect["item_id"])
            if inside is None:
                return ""
            await self.store.atomic(*self._move(member.id, inside["id"], effect["number"]))
            return f"You got {effect['number']:,} × {inside['name']}."
        if kind in ("boost", "shield"):
            _, until = await self.store.effect(member.id, kind)
            until = max(until, now) + effect["hours"] * 3600
            await self.store.set_effect(member.id, kind, effect.get("percent", 1), until)
            said = f"You earn {effect['percent']}%" if kind == "boost" else "Nobody can rob you"
            return f"{said} until <t:{until}:f>."
        await self._ask_staff(member, good, note, config)
        return "Staff know about it and will take care of it."

    # ---------------------------------------------------------------- requests

    async def _ask_staff(self, member, good: dict, note: str, config):
        request_id = await self.store.add_request(member.id, good["id"], good["name"], note)
        channel = self.service.channel(config.request_channel_id)
        if channel is None:
            return
        embed = discord.Embed(
            title=f"Request: {good['name']}"[:256], color=0x4F46E5,
            description=f"{member.mention} ({plain(member.display_name)}) used this item."
                        + (f"\n> {plain(note)}" if note else ""),
        )
        view = RequestButtons(request_id)
        view.stop()
        try:
            message = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
        except (discord.HTTPException, *UNREACHABLE) as error:
            # It is still on the page.
            self.log.warning("A request could not be posted in #%s: %s", channel.name, type(error).__name__)
        else:
            await self.store.note_posted(request_id, channel.id, message.id)

    @operation
    async def close(self, request_id: int, give_back: bool, by: int = 0) -> str:
        """Staff took care of a request, or did not and give the item back. Returns what happened, for the message."""
        request = await self.store.request(request_id)
        if request is None:
            raise ShopError("That request no longer exists.", 404)
        async with self.service.lock(request["user_id"]):
            request = await self.store.request(request_id)
            if request["done_at"]:
                raise ShopError("Somebody already took care of that.", 409)
            good = self.goods.get(request["item_id"])
            if give_back and good is None:
                raise ShopError("The item no longer exists, so it cannot be given back.")
            await self.store.close_request(request_id)
            if give_back and not good["reusable"]:
                await self.store.atomic(*self._move(request["user_id"], good["id"], 1))
        await self.store.record("refused" if give_back else "done", request["user_id"], 0, request["name"], by)
        name = plain(request["name"])
        await self._tell(request["user_id"], f"Your request **{name}** was not fulfilled. The item is back in your "
                                             "inventory." if give_back else f"Your request **{name}** is done.")
        return "The item was given back" if give_back else "Done"

    async def _tell(self, user_id: int, text: str):
        guild = self.service.guild
        member = guild.get_member(user_id) if guild else None
        if member is not None:
            try:
                await member.send(text, allowed_mentions=discord.AllowedMentions.none())
            except (discord.HTTPException, *UNREACHABLE):
                pass  # They do not accept private messages.

    async def tidy(self, request_id: int, outcome: str):
        """Take the buttons off the message in Discord, after a request was closed on the page."""
        request = await self.store.request(request_id)
        channel = self.service.channel(request["channel_id"]) if request else None
        if channel is None or not request["message_id"]:
            return
        embed = discord.Embed(title=f"Request: {request['name']}"[:256], color=0x3F4147,
                              description=f"From <@{request['user_id']}>"
                                          + (f"\n> {plain(request['note'])}" if request["note"] else ""))
        embed.set_footer(text=outcome)
        try:
            await channel.get_partial_message(request["message_id"]).edit(embed=embed, view=None)
        except (discord.HTTPException, *UNREACHABLE):
            pass  # It was deleted.


