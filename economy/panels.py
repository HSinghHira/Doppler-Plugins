"""Messages with buttons and menus: the leaderboard, the shop, and offers between members."""

import discord

from .errors import ShopError
from .money import count, plain
from .service import EconomyService

PER_PAGE = 10
COLOR = 0x4F46E5
NOBODY = discord.AllowedMentions.none()


async def reply(interaction: discord.Interaction, content: str | None = None, **options):
    """Answer whether or not the interaction was answered before."""
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    options = {"ephemeral": True, "allowed_mentions": NOBODY, **options}
    try:
        await send(content, **options)
    except discord.HTTPException:
        pass  # The interaction expired, so there is nobody left to tell.


class Panel(discord.ui.View):
    """A message with buttons for the one member who asked for it."""

    hint = ""
    lasts = 180

    def __init__(self, service: EconomyService, interaction: discord.Interaction):
        super().__init__(timeout=self.lasts)
        self.service, self.origin, self.owner_id = service, interaction, interaction.user.id
        service.views.add(self)

    def stop(self):
        self.service.views.discard(self)
        super().stop()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await reply(interaction, self.hint)
        return False

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        if isinstance(error, ShopError):
            await reply(interaction, f"❌ {error.message}")
        else:
            self.service.log.error("A button of Economy failed.", exc_info=error)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    async def on_timeout(self):
        self.service.views.discard(self)
        try:
            await self.origin.edit_original_response(view=None)
        except discord.HTTPException:
            pass  # The message was deleted.


class Board(Panel):
    """The leaderboard, with buttons to turn its pages."""

    hint = "Use `/richest` to turn the pages yourself."

    def __init__(self, service: EconomyService, interaction: discord.Interaction, page: int, sort: str = "total"):
        super().__init__(service, interaction)
        self.page, self.pages, self.sort = page, 1, sort

    async def embed(self) -> discord.Embed:
        board = await self.service.leaderboard((self.page - 1) * PER_PAGE, PER_PAGE, sort=self.sort)
        self.pages = max(1, -(-board["total"] // PER_PAGE))
        if self.page > self.pages:
            self.page = self.pages
            board = await self.service.leaderboard((self.page - 1) * PER_PAGE, PER_PAGE, sort=self.sort)
        currency, medals = await self.service.currency(), {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = [
            f"{medals.get(entry['rank'], '**#' + str(entry['rank']) + '**')} {plain(entry['name'])} · "
            f"{currency.text(entry[self.sort])}"
            for entry in board["members"]
        ]
        titles = {"bank": "Most in the bank", "wallet": "Most in the wallet"}
        embed = discord.Embed(
            title=titles.get(self.sort, "Richest members"), color=COLOR,
            description="\n".join(lines)[:4096] or "Nobody has earned anything yet. Start chatting!",
        )
        embed.set_footer(text=f"Page {self.page} of {self.pages}")
        self.previous.disabled, self.next.disabled = self.page <= 1, self.page >= self.pages
        return embed

    async def _turn(self, interaction: discord.Interaction, by: int):
        self.page += by
        await interaction.response.edit_message(embed=await self.embed(), view=self)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, _):
        await self._turn(interaction, -1)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, _):
        await self._turn(interaction, 1)


def icon_of(good: dict) -> str:
    return f"{good['icon']} " if good["icon"] else ""


def menu_icon(good: dict) -> str:
    """Menus show the server's own emoji as plain text, so leave those out."""
    return "" if good["icon"].startswith("<") else icon_of(good)


def used_text(used: dict) -> str:
    return "\n".join(part for part in (used["reply"], *used["lines"]) if part)


class ShopPanel(Panel):
    """The shop: roles and items in one list, a menu to choose from, and a question before anything is paid."""

    hint = "Use `/shop` to buy something yourself."

    def __init__(self, service: EconomyService, interaction: discord.Interaction):
        super().__init__(service, interaction)
        self.page, self.pages = 1, 1
        self.entries: dict[str, dict] = {}
        self.chosen: dict | None = None
        self.choose.options = [discord.SelectOption(label="Nothing")]  # Replaced before anybody sees it.

    async def _offers(self, member, currency) -> list[dict]:
        """Roles first. Each with its line in the list, and whether this member can get it."""
        offers = []
        for offer in await self.service.shop.offers(member):
            lasts = f" for {count(offer['days'], 'day')}" if offer["days"] else ""
            state = [f"<@&{offer['role_id']}> · **{offer['price']:,}**{lasts}"]
            if offer["owned"]:
                state.append("✅ yours")
            elif offer["left"] is not None:
                state.append(f"{offer['left']:,} left" if offer["left"] else "sold out")
            offers.append({
                "key": f"role:{offer['role_id']}", "line": " · ".join(state), "description": offer["description"],
                "label": f"@{offer['role'].name}", "price": offer["price"], "can": not offer["owned"] and
                offer["left"] != 0, "menu": currency.plain(offer["price"]) + lasts, "days": offer["days"],
                "what": f"{offer['role'].mention}{lasts}", "title": "Buy this role?", "more": [],
            })
        owned = {good["id"]: number for good, number in await self.service.items.inventory(member)}
        for good in self.service.items.goods.values():
            if not good["listed"]:
                continue
            state = [f"{icon_of(good)}**{plain(good['name'])}** · **{good['price']:,}**"]
            if good["id"] in owned:
                state.append(f"you have {owned[good['id']]:,}")
            if good["stock"] >= 0:
                state.append(f"{good['stock']:,} left" if good["stock"] else "sold out")
            allowed = self.service.items.may_buy(member, good)
            if not allowed:
                state.append(f"only for <@&{good['need_role_id']}>")
            offers.append({
                "key": f"item:{good['id']}", "line": " · ".join(state), "description": good["description"],
                "label": menu_icon(good) + good["name"], "price": good["price"], "can": allowed and good["stock"] != 0
                and owned.get(good["id"], 0) < (good["most"] or 10**9), "menu": currency.plain(good["price"]),
                "what": f"{icon_of(good)}**{plain(good['name'])}**", "title": "Buy this item?", "days": 0,
                "more": self.service.items.describe(good, currency)[1:],
            })
        return offers

    async def show(self) -> discord.Embed:
        member, self.chosen = self.origin.user, None
        currency = await self.service.currency()
        offers = await self._offers(member, currency)
        self.pages = max(1, -(-len(offers) // PER_PAGE))
        self.page = min(self.page, self.pages)
        shown = offers[(self.page - 1) * PER_PAGE:self.page * PER_PAGE]
        lines = [
            offer["line"] + (f"\n-# {offer['description']}" if offer["description"] else "") for offer in shown
        ]
        embed = discord.Embed(
            title="Shop", color=COLOR, description="\n".join(lines)[:4096] or "There is nothing for sale yet."
        )
        have = (await self.service.balance(member))["wallet"]
        embed.add_field(name="In your wallet", value=currency.text(have))
        self.clear_items()
        self.entries = {offer["key"]: offer for offer in shown if offer["can"]}
        if self.entries:
            self.choose.options = [
                discord.SelectOption(label=offer["label"][:100], value=key, description=offer["menu"][:100])
                for key, offer in self.entries.items()
            ]
            self.add_item(self.choose)
        if self.pages > 1:
            embed.set_footer(text=f"Page {self.page} of {self.pages}")
            self.previous.disabled, self.next.disabled = self.page <= 1, self.page >= self.pages
            self.add_item(self.previous).add_item(self.next)
        return embed

    @discord.ui.select(placeholder="Buy something")
    async def choose(self, interaction: discord.Interaction, menu: discord.ui.Select):
        offer = self.chosen = self.entries[menu.values[0]]
        currency = await self.service.currency()
        have = (await self.service.balance(interaction.user))["wallet"]
        embed = discord.Embed(
            title=offer["title"], color=COLOR,
            description="\n".join([
                f"{offer['what']} costs {currency.text(offer['price'])}.", f"You have {currency.text(have)}.",
                *(f"-# {line}" for line in offer["more"]),
            ])[:4096],
        )
        self.clear_items().add_item(self.confirm).add_item(self.back)
        await interaction.response.edit_message(embed=embed, view=self)

    async def _turn(self, interaction: discord.Interaction, by: int):
        self.page = max(1, self.page + by)
        await interaction.response.edit_message(embed=await self.show(), view=self)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, _):
        await self._turn(interaction, -1)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, _):
        await self._turn(interaction, 1)

    @discord.ui.button(label="Buy", style=discord.ButtonStyle.primary)
    async def confirm(self, interaction: discord.Interaction, _):
        offer, self.chosen = self.chosen, None
        if offer is None:
            return  # Pressed twice.
        self.stop()
        await interaction.response.defer()
        try:
            text = await purchase(self.service, interaction.user, offer["key"], offer["price"], offer["days"])
        except ShopError as error:
            text = f"❌ {error.message}"
        except Exception:
            self.service.log.exception("A purchase failed.")
            text = "❌ Something went wrong. Ask staff whether your coins were taken."
        try:
            await interaction.edit_original_response(content=text, embed=None, view=None)
        except discord.HTTPException:
            pass  # The message is gone.

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary)
    async def back(self, interaction: discord.Interaction, _):
        await interaction.response.edit_message(embed=await self.show(), view=self)


async def purchase(service: EconomyService, member, key: str, price: int, days: int = 0, number: int = 1) -> str:
    """Buy a role or an item, and say what happened."""
    kind, _, number_id = key.partition(":")
    currency = await service.currency()
    if kind == "role":
        bought = await service.shop.buy(member, int(number_id), price, days)
        text = f"✅ You now have {bought['role'].mention}"
        text += f" until <t:{bought['expires_at']}:f>." if bought["expires_at"] else "."
        return f"{text} {currency.text(bought['balance'])} left."
    bought = await service.items.buy(member, int(number_id), price, number)
    what = f"{icon_of(bought['good'])}{plain(bought['good']['name'])}"
    text = f"✅ You bought {bought['number']:,} × {what}. {currency.text(bought['balance'])} left."
    if bought["used"]:
        return f"{text}\n{used_text(bought['used'])}"[:2000]
    return text if not bought["good"]["effects"] else f"{text} Use it with `/item use`."


class Offer(Panel):
    """An item that one member offers to another. Only the other one can accept."""

    hint = "This offer is not for you."
    lasts = 300

    def __init__(self, service: EconomyService, interaction: discord.Interaction, buyer, good: dict, number: int,
                 price: int):
        super().__init__(service, interaction)
        self.seller, self.buyer, self.good, self.number, self.price = interaction.user, buyer, good, number, price
        self.owner_id = buyer.id
        self.answered = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # The seller may take the offer back.
        if interaction.user.id == self.seller.id and interaction.data.get("custom_id") == self.decline.custom_id:
            return True
        return await super().interaction_check(interaction)

    async def _finish(self, interaction: discord.Interaction, text: str):
        self.stop()
        await interaction.response.edit_message(content=text[:2000], view=None, allowed_mentions=NOBODY)

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, _):
        if self.answered:
            return
        self.answered = True
        try:
            await self.service.items.trade(self.seller, interaction.user, self.good["id"], self.number, self.price)
        except BaseException:
            self.answered = False  # They can try again, for example after a withdrawal.
            raise
        what = f"{self.number:,} × {icon_of(self.good)}{plain(self.good['name'])}"
        paid = f" for {(await self.service.currency()).text(self.price)}" if self.price else ""
        await self._finish(interaction, f"✅ {self.buyer.mention} got {what} from {self.seller.mention}{paid}.")

    @discord.ui.button(label="Decline", style=discord.ButtonStyle.secondary)
    async def decline(self, interaction: discord.Interaction, _):
        if self.answered:
            return
        self.answered = True
        back = interaction.user.id == self.seller.id
        await self._finish(interaction, f"{interaction.user.mention} {'took the offer back' if back else 'declined'}.")
