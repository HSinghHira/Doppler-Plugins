"""Slash commands, and messages that earn coins."""

import discord
from discord import app_commands
from discord.ext import commands

from .access import MAX_COINS
from .errors import ShopError
from .item_form import MAX_NUMBER
from .items import PREFIX
from .money import count, plain
from .panels import COLOR, Board, Offer, ShopPanel, icon_of, menu_icon, purchase, reply, used_text
from .service import EconomyService
from .shop import MAX_DAYS, MAX_DESCRIPTION, MAX_PLACES

Amount = app_commands.Range[int, 1, MAX_COINS]
Number = app_commands.Range[int, 1, MAX_NUMBER]
FLOWS = {
    "chat": "Messages", "voice": "Voice channels", "daily": "Daily rewards", "activities": "Work and activities",
    "income": "Role income", "start": "Coins for new members", "shop": "Roles in the shop", "items": "Items",
    "rob": "Fines for robbing", "staff": "Staff",
}
SORTS = [app_commands.Choice(name=name, value=value)
         for name, value in (("Wallet and bank", "total"), ("Wallet", "wallet"), ("Bank", "bank"))]


def choices(goods, current: str, label) -> list[app_commands.Choice]:
    """What Discord suggests while somebody types. It shows 25 at most."""
    wanted = current.casefold()
    return [app_commands.Choice(name=label(good)[:100], value=str(good["id"]))
            for good in goods if wanted in good["name"].casefold()][:25]


class EconomyCog(commands.Cog):
    admin = app_commands.Group(
        name="economy-admin", description="Change coins and the shop", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )
    bank = app_commands.Group(name="bank", description="Keep your coins safe", guild_only=True)
    item = app_commands.Group(name="item", description="Use, sell and pass on your items", guild_only=True)

    def __init__(self, service: EconomyService):
        self.service = service

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
        if isinstance(original, app_commands.MissingPermissions):
            await reply(interaction, "❌ You need the Manage Server permission to do that.")
        elif isinstance(original, app_commands.CommandOnCooldown):
            await reply(interaction, f"❌ Try again in {round(original.retry_after) + 1} seconds.")
        elif isinstance(original, ShopError):
            await reply(interaction, f"❌ {original.message}")
        else:
            self.service.log.error("An Economy command failed.", exc_info=original)
            await reply(interaction, "❌ Something went wrong. The details are in the bot's log.")

    # ---------------------------------------------------------------- members

    @app_commands.command(name="balance", description="Show how much you have, or somebody else")
    @app_commands.describe(member="Whose balance to show")
    @app_commands.guild_only()
    async def balance(self, interaction: discord.Interaction, member: discord.Member | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        person = member or interaction.user
        found, currency = await self.service.balance(person), await self.service.currency()
        embed = discord.Embed(title=f"Coins of {plain(person.display_name)}"[:256], color=COLOR)
        embed.add_field(name="Wallet", value=currency.text(found["wallet"]))
        if found["bank"] or (await self.service.config()).bank:
            embed.add_field(name="Bank", value=currency.text(found["bank"]))
            embed.add_field(name="Together", value=currency.text(found["total"]))
        notes = [f"Place #{found['rank']:,} on the server"] if found["rank"] else []
        if found["percent"] != 100:
            until = f", with a boost until <t:{found['boost'][1]}:f>" if found["boost"][0] else ""
            notes.append(f"Earns {found['percent']}%{until}")
        if found["shield"]:
            notes.append(f"Protected from robbery until <t:{found['shield']}:f>")
        embed.description = "\n".join(notes)
        await reply(interaction, embed=embed)

    @app_commands.command(name="daily", description="Get your daily reward")
    @app_commands.guild_only()
    async def daily(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        got, currency = await self.service.claim_daily(interaction.user), await self.service.currency()
        await reply(
            interaction,
            f"✅ You got {currency.text(got['amount'])} and now have {currency.text(got['balance'])}.\n"
            f"That is {count(got['streak'], 'day')} in a row. Come back <t:{got['next']}:R>, "
            f"and before <t:{got['lost']}:f> to keep going.",
        )

    @app_commands.command(name="pay", description="Give some of your coins to another member")
    @app_commands.describe(member="Who gets them", amount="How many")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(5, 60)
    async def pay(self, interaction: discord.Interaction, member: discord.Member, amount: Amount):
        # Only the sender sees a refusal, and everybody the payment.
        await self.service.pay(interaction.user, member, amount)
        currency = await self.service.currency()
        await reply(
            interaction, f"{interaction.user.mention} paid {member.mention} {currency.text(amount)}.",
            ephemeral=False, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]),
        )

    @app_commands.command(name="richest", description="Show who has the most")
    @app_commands.describe(page="Which page to start on", by="What to compare")
    @app_commands.choices(by=SORTS)
    @app_commands.guild_only()
    @app_commands.checks.cooldown(3, 30)
    async def richest(self, interaction: discord.Interaction, page: app_commands.Range[int, 1, 100_000] = 1,
                      by: str = "total"):
        await interaction.response.defer(thinking=True)
        board = Board(self.service, interaction, page, by)
        try:
            embed = await board.embed()
        except BaseException:
            board.stop()
            raise
        if board.pages > 1:
            await reply(interaction, embed=embed, view=board, ephemeral=False)
        else:
            board.stop()
            await reply(interaction, embed=embed, ephemeral=False)

    @app_commands.command(name="shop", description="Buy roles and items with your coins")
    @app_commands.guild_only()
    async def shop(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        panel = ShopPanel(self.service, interaction)
        try:
            embed = await panel.show()
        except BaseException:
            panel.stop()
            raise
        if panel.children:
            await reply(interaction, embed=embed, view=panel)
        else:
            panel.stop()
            await reply(interaction, embed=embed)

    @app_commands.command(name="buy", description="Buy a role or an item by its name")
    @app_commands.describe(what="What to buy", amount="How many, for items")
    @app_commands.guild_only()
    async def buy(self, interaction: discord.Interaction, what: str, amount: Number = 1):
        key, price, days = self._offer(interaction.guild, what)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await reply(interaction, await purchase(self.service, interaction.user, key, price, days, amount))

    def _offers(self, guild) -> list[dict]:
        """Everything for sale, in the form that `choices` wants."""
        roles = [{"id": f"role:{role_id}", "name": role.name, "price": offer["price"], "days": offer["days"]}
                 for role_id, offer in self.service.shop.items.items() if (role := guild.get_role(role_id))]
        return roles + [{"id": f"item:{good['id']}", "name": good["name"], "price": good["price"], "days": 0}
                        for good in self.service.items.goods.values() if good["listed"]]

    def _offer(self, guild, what: str) -> tuple[str, int, int]:
        wanted = what.strip().casefold().removeprefix("@")
        for offer in self._offers(guild):
            if wanted in (offer["id"], offer["name"].casefold()):
                return offer["id"], offer["price"], offer["days"]
        raise ShopError("That is not for sale. Use `/shop` to see what is.")

    @buy.autocomplete("what")
    async def _complete_offer(self, interaction: discord.Interaction, current: str):
        return choices(self._offers(interaction.guild), current, lambda offer: f"{offer['name']} · {offer['price']:,}")

    # ---------------------------------------------------------------- earning

    async def _do(self, interaction: discord.Interaction, activity: dict):
        # Only the member sees a refusal, and everybody what happened.
        result = await self.service.income.do(interaction.user, activity["id"])
        embed = discord.Embed(description=result["text"], color=0x22C55E if result["won"] else 0xEF4444)
        embed.set_author(name=interaction.user.display_name, icon_url=interaction.user.display_avatar.url)
        await reply(interaction, embed=embed, ephemeral=False)

    @app_commands.command(name="work", description="Earn some coins with honest work")
    @app_commands.guild_only()
    async def work(self, interaction: discord.Interaction):
        await self._do(interaction, self.service.income.by_key("work"))

    @app_commands.command(name="crime", description="Earn more, or get caught and pay a fine")
    @app_commands.guild_only()
    async def crime(self, interaction: discord.Interaction):
        await self._do(interaction, self.service.income.by_key("crime"))

    @app_commands.command(name="activity", description="Do something else to earn coins")
    @app_commands.describe(name="What to do")
    @app_commands.guild_only()
    async def activity(self, interaction: discord.Interaction, name: str):
        await self._do(interaction, self.service.income.find(name))

    @activity.autocomplete("name")
    async def _complete_activity(self, interaction: discord.Interaction, current: str):
        return choices(self.service.income.offered(), current, lambda activity: activity["name"])

    @app_commands.command(name="rob", description="Try to steal from another member's wallet")
    @app_commands.describe(member="Whom to rob")
    @app_commands.guild_only()
    async def rob(self, interaction: discord.Interaction, member: discord.Member):
        result = await self.service.income.rob(interaction.user, member)
        amount, robber = (await self.service.currency()).text(result["amount"]), interaction.user.mention
        text = f"💰 {robber} robbed {member.mention} and got away with {amount}!" if result["won"] else \
            f"🚨 {robber} tried to rob {member.mention}, was caught and paid {amount}."
        await reply(interaction, text, ephemeral=False,
                    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]))

    @app_commands.command(name="collect", description="Collect the income of your roles")
    @app_commands.guild_only()
    async def collect(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        got, currency = await self.service.income.collect(interaction.user), await self.service.currency()
        lines = [f"<@&{role_id}>: {currency.text(amount)}" for role_id, amount in got["paid"]]
        await reply(interaction, "\n".join(["✅ Your income:", *lines, f"There is more <t:{got['again']}:R>."]))

    # ------------------------------------------------------------------- bank

    async def _moved(self, interaction, moved: dict, where: str):
        currency = await self.service.currency()
        amount, wallet, bank = (currency.text(moved[key]) for key in ("amount", "wallet", "bank"))
        await reply(interaction, f"✅ {amount} {where}. Wallet: {wallet} · Bank: {bank}")

    @bank.command(name="deposit", description="Put coins into the bank, where nobody can steal them")
    @app_commands.describe(amount="How many. Leave it out for all")
    async def deposit(self, interaction: discord.Interaction, amount: Amount | None = None):
        await self._moved(interaction, await self.service.purse.deposit(interaction.user, amount), "are in the bank")

    @bank.command(name="withdraw", description="Take coins out of the bank")
    @app_commands.describe(amount="How many. Leave it out for all")
    async def withdraw(self, interaction: discord.Interaction, amount: Amount | None = None):
        await self._moved(interaction, await self.service.purse.withdraw(interaction.user, amount),
                          "are in your wallet")

    # ------------------------------------------------------------------ items

    async def _complete_own(self, interaction: discord.Interaction, current: str):
        owned = await self.service.items.inventory(interaction.user)
        numbers = {good["id"]: number for good, number in owned}
        return choices([good for good, _ in owned], current,
                       lambda good: f"{menu_icon(good)}{good['name']} ({numbers[good['id']]:,})")

    async def _complete_item(self, interaction: discord.Interaction, current: str):
        staff = interaction.permissions.manage_guild
        return choices([good for good in self.service.items.goods.values() if good["listed"] or staff], current,
                       lambda good: menu_icon(good) + good["name"])

    @app_commands.command(name="inventory", description="Show your items, or somebody else's")
    @app_commands.describe(member="Whose items to show")
    @app_commands.guild_only()
    async def inventory(self, interaction: discord.Interaction, member: discord.Member | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        person = member or interaction.user
        lines = [f"{icon_of(good)}**{plain(good['name'])}** × {number:,}"
                 for good, number in await self.service.items.inventory(person)]
        embed = discord.Embed(title=f"Items of {plain(person.display_name)}"[:256], color=COLOR,
                              description="\n".join(lines)[:4096] or "Nothing yet. Look at `/shop`.")
        await reply(interaction, embed=embed)

    @item.command(name="info", description="Show what an item costs and does")
    @app_commands.describe(item="The item")
    @app_commands.autocomplete(item=_complete_item)
    async def item_info(self, interaction: discord.Interaction, item: str):
        good, currency = self.service.items.find(item), await self.service.currency()
        lines = [good["description"], *self.service.items.describe(good, currency)]
        embed = discord.Embed(title=f"{icon_of(good)}{good['name']}"[:256], color=COLOR,
                              description="\n".join(line for line in lines if line)[:4096])
        await reply(interaction, embed=embed)

    @item.command(name="use", description="Use an item you have")
    @app_commands.describe(item="The item", amount="How many", note="A note for staff, if they have to do something")
    @app_commands.autocomplete(item=_complete_own)
    async def item_use(
        self, interaction: discord.Interaction, item: str, amount: app_commands.Range[int, 1, 100] = 1,
        note: app_commands.Range[str, 0, 300] = "",
    ):
        good = self.service.items.find(item)
        await interaction.response.defer(ephemeral=True, thinking=True)
        used = await self.service.items.use(interaction.user, good["id"], amount, note)
        what = f"{amount:,} × " if amount > 1 else ""
        text = f"{icon_of(good)}You used {what}**{plain(good['name'])}**.\n{used_text(used)}"
        await reply(interaction, text if len(text) <= 2000 else text[:1999] + "…")

    @item.command(name="sell", description="Sell an item back to the shop")
    @app_commands.describe(item="The item", amount="How many")
    @app_commands.autocomplete(item=_complete_own)
    async def item_sell(self, interaction: discord.Interaction, item: str, amount: Number = 1):
        sold = await self.service.items.sell_back(interaction.user, self.service.items.find(item)["id"], amount)
        value = (await self.service.currency()).text(sold["value"])
        await reply(interaction, f"✅ You sold {amount:,} × {plain(sold['good']['name'])} for {value}.")

    @item.command(name="offer", description="Offer an item to another member, for coins or as a gift")
    @app_commands.describe(member="Who can have it", item="The item", price="What you want for it. 0 is a gift",
                           amount="How many")
    @app_commands.autocomplete(item=_complete_own)
    @app_commands.checks.cooldown(5, 60)
    async def item_offer(
        self, interaction: discord.Interaction, member: discord.Member, item: str,
        price: app_commands.Range[int, 0, MAX_COINS] = 0, amount: Number = 1,
    ):
        good = await self.service.items.check_offer(
            interaction.user, member, self.service.items.find(item)["id"], amount
        )
        cost = f"for {(await self.service.currency()).text(price)}" if price else "as a gift"
        await reply(
            interaction,
            f"{member.mention}, {interaction.user.mention} offers you {amount:,} × {icon_of(good)}"
            f"**{plain(good['name'])}** {cost}. The offer lasts 5 minutes.",
            view=Offer(self.service, interaction, member, good, amount, price), ephemeral=False,
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]),
        )

    @item.command(name="top", description="Show who has the most of an item")
    @app_commands.describe(item="The item")
    @app_commands.autocomplete(item=_complete_item)
    async def item_top(self, interaction: discord.Interaction, item: str):
        good, lines = self.service.items.find(item), []
        for user_id, number in await self.service.store.owners(good["id"]):
            if (person := interaction.guild.get_member(user_id)) and len(lines) < 10:
                lines.append(f"**#{len(lines) + 1}** {plain(person.display_name)} · {number:,}")
        embed = discord.Embed(title=f"Most {good['name']}"[:256], color=COLOR,
                              description="\n".join(lines) or "Nobody has one.")
        await reply(interaction, embed=embed)

    # ------------------------------------------------------------------ staff

    async def _change(self, interaction, member, action: str, amount: int):
        await interaction.response.defer(ephemeral=True, thinking=True)
        now = await self.service.change(member, action, amount, interaction.user.id)
        await reply(interaction, f"✅ {member.mention} now has {(await self.service.currency()).text(now)}.")

    @admin.command(name="give", description="Give a member coins")
    @app_commands.describe(member="Who gets them", amount="How many")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def give(self, interaction: discord.Interaction, member: discord.Member, amount: Amount):
        await self._change(interaction, member, "give", amount)

    @admin.command(name="take", description="Take coins from a member")
    @app_commands.describe(member="Who loses them", amount="How many")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def take(self, interaction: discord.Interaction, member: discord.Member, amount: Amount):
        await self._change(interaction, member, "take", amount)

    @admin.command(name="set", description="Set how many coins a member has")
    @app_commands.describe(member="Whose coins to set", amount="How many they have afterwards")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def set(
        self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 0, MAX_COINS]
    ):
        await self._change(interaction, member, "set", amount)

    @admin.command(name="sell", description="Put a role into the shop, or change its offer")
    @app_commands.describe(
        role="The role", price="What it costs", description="A few words about it",
        days="How many days members keep it. Leave it out to sell it for good",
        places="How many members can have it at the same time. Leave it out for no limit",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def sell(
        self, interaction: discord.Interaction, role: discord.Role, price: Amount,
        description: app_commands.Range[str, 0, MAX_DESCRIPTION] = "",
        days: app_commands.Range[int, 0, MAX_DAYS] = 0, places: app_commands.Range[int, 0, MAX_PLACES] = 0,
    ):
        user = interaction.user
        if role >= user.top_role and user.id != interaction.guild.owner_id:
            raise ShopError("You can only sell roles below your own highest role.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.service.shop.put(role, price, description, days, places)
        lasts = f" for {count(days, 'day')}" if days else ""
        text = f"✅ {role.mention} costs {(await self.service.currency()).text(price)}{lasts}."
        problems = (await self.service.overview())["problems"]
        await reply(interaction, "\n".join([text, *(f"⚠️ {problem}" for problem in problems)])[:2000])

    @admin.command(name="unsell", description="Take a role out of the shop. Members who bought it keep it")
    @app_commands.describe(role="The role")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def unsell(self, interaction: discord.Interaction, role: discord.Role):
        await self.service.shop.remove(role.id)
        await reply(interaction, f"✅ {role.mention} is no longer for sale.")

    async def _everybody(self, interaction, role, action: str, amount: int):
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.service.change_role(role.id, action, amount, interaction.user.id)
        moved = (await self.service.currency()).text(result["coins"])
        done = "got" if action == "give" else "lost"
        await reply(interaction, f"✅ {count(result['members'], 'member')} with {role.mention} {done} {moved} in all.")

    @admin.command(name="give-role", description="Give coins to everybody with a role")
    @app_commands.describe(role="Whose members get them", amount="How many each")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def give_role(self, interaction: discord.Interaction, role: discord.Role, amount: Amount):
        await self._everybody(interaction, role, "give", amount)

    @admin.command(name="take-role", description="Take coins from everybody with a role")
    @app_commands.describe(role="Whose members lose them", amount="How many each, or what they have")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def take_role(self, interaction: discord.Interaction, role: discord.Role, amount: Amount):
        await self._everybody(interaction, role, "take", amount)

    @admin.command(name="item-add", description="Put a new item into the shop. The page has more options")
    @app_commands.describe(
        name="What it is called", price="What it costs", description="A few words about it", icon="An emoji",
        stock="How many there are. Leave it out for no limit", role="A role members get when they use it",
        days="How many days they keep the role. Leave it out to give it for good",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def item_add(
        self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 50], price: Amount,
        description: app_commands.Range[str, 0, 300] = "", icon: app_commands.Range[str, 0, 64] = "",
        stock: app_commands.Range[int, 0, MAX_NUMBER] | None = None, role: discord.Role | None = None,
        days: app_commands.Range[int, 0, MAX_DAYS] = 0,
    ):
        user = interaction.user
        if role is not None and role >= user.top_role and user.id != interaction.guild.owner_id:
            raise ShopError("You can only sell roles below your own highest role.")
        effects = [] if role is None else [{"kind": "role", "role_id": str(role.id), "days": days, "chance": 100}]
        await self.service.items.put({
            "name": name, "icon": icon, "description": description, "reply": "", "price": price, "sell_price": 0,
            "stock": -1 if stock is None else stock, "most": 0, "use_wait": 0, "listed": True, "instant": False,
            "tradable": True, "reusable": False, "effects": effects,
        })
        await reply(interaction, f"✅ {plain(name)} costs {(await self.service.currency()).text(price)}.")

    @admin.command(name="item-remove", description="Delete an item, also from everybody who has it")
    @app_commands.describe(item="The item", confirm="Members get nothing back for it")
    @app_commands.autocomplete(item=_complete_item)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def item_remove(self, interaction: discord.Interaction, item: str, confirm: bool = False):
        good = self.service.items.find(item)
        owners = len(await self.service.store.owners(good["id"]))
        if owners and not confirm:
            raise ShopError(f"{count(owners, 'member')} would lose this item. Run it again with `confirm` to go ahead.")
        await self.service.items.remove(good["id"])
        await reply(interaction, f"✅ {plain(good['name'])} is deleted.")

    async def _hand_out(self, interaction, member, item: str, number: int):
        good = self.service.items.find(item)
        now = await self.service.items.hand_out(member, good["id"], number, interaction.user.id)
        await reply(interaction, f"✅ {member.mention} now has {now:,} × {plain(good['name'])}.")

    @admin.command(name="item-give", description="Give a member an item for free")
    @app_commands.describe(member="Who gets it", item="The item", amount="How many")
    @app_commands.autocomplete(item=_complete_item)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def item_give(
        self, interaction: discord.Interaction, member: discord.Member, item: str, amount: Number = 1
    ):
        await self._hand_out(interaction, member, item, amount)

    @admin.command(name="item-take", description="Take an item from a member")
    @app_commands.describe(member="Who loses it", item="The item", amount="How many")
    @app_commands.autocomplete(item=_complete_item)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def item_take(
        self, interaction: discord.Interaction, member: discord.Member, item: str, amount: Number = 1
    ):
        await self._hand_out(interaction, member, item, -amount)

    @admin.command(name="income", description="Pay a role regularly, or stop with an amount of 0")
    @app_commands.describe(role="The role", amount="How many coins each time", hours="How often, in hours")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def set_income(
        self, interaction: discord.Interaction, role: discord.Role, amount: app_commands.Range[int, 0, MAX_COINS],
        hours: app_commands.Range[int, 1, 720] = 24,
    ):
        if not amount:
            await self.service.income.forget_role("incomes", role.id)
            await reply(interaction, f"✅ {role.mention} has no income any more.")
            return
        await self.service.income.set_income(role.id, amount, hours)
        text = (await self.service.currency()).text(amount)
        await reply(interaction, f"✅ Members with {role.mention} get {text} every {count(hours, 'hour')}.")

    @admin.command(name="stats", description="Show how many coins there are, and where they came from")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def stats(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        found, currency = await self.service.statistics(), await self.service.currency()
        embed = discord.Embed(title="Economy", color=COLOR)
        embed.add_field(name="In wallets", value=currency.text(found["wallets"]))
        embed.add_field(name="In the bank", value=currency.text(found["bank"]))
        embed.add_field(name="Typical member", value=currency.text(found["middle"]))
        lines = [f"**{FLOWS.get(flow['kind'], flow['kind'])}** +{flow['plus']:,} · −{flow['minus']:,}"
                 for flow in found["flows"]]
        embed.add_field(name=f"Last {found['days']} days", value="\n".join(lines) or "Nothing yet.", inline=False)
        await reply(interaction, embed=embed)

    @admin.command(name="status", description="Show anything that is in the way")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def status(self, interaction: discord.Interaction):
        overview = await self.service.overview()
        lines = [f"⚠️ {problem}" for problem in overview["problems"]] or ["✅ Everything works."]
        if not overview["connected"]:
            lines = ["The bot is still connecting to Discord. Try again in a moment."]
        await reply(interaction, "\n".join(lines)[:2000])

    # ----------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        """The buttons below a request to staff."""
        if interaction.type is not discord.InteractionType.component:
            return
        custom_id = interaction.data.get("custom_id", "")
        if not custom_id.startswith(PREFIX):
            return
        try:
            action, _, request_id = custom_id.removeprefix(PREFIX).partition(":")
            if not interaction.permissions.manage_guild:
                raise app_commands.MissingPermissions(["manage_guild"])
            await interaction.response.defer(ephemeral=True, thinking=True)
            outcome = await self.service.items.close(int(request_id), action == "refuse", interaction.user.id)
            await self.service.items.tidy(int(request_id), f"{outcome} · {interaction.user.display_name}")
            await reply(interaction, f"✅ {outcome}.")
        except Exception as error:
            await self.cog_app_command_error(interaction, error)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        person = message.author
        if message.guild is None or person.bot or message.webhook_id or not hasattr(person, "roles"):
            return
        if message.type in (discord.MessageType.default, discord.MessageType.reply):
            try:
                await self.service.chatted(message)
            except ShopError:
                pass  # The plugin is stopping.
