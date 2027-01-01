"""Slash commands, the shop and the leaderboard in Discord, and messages that earn coins."""

import discord
from discord import app_commands
from discord.ext import commands

from .access import MAX_COINS
from .errors import ShopError
from .money import count, plain
from .service import EconomyService
from .shop import MAX_DAYS, MAX_DESCRIPTION, MAX_PLACES

PER_PAGE = 10
COLOR = 0x4F46E5
NOBODY = discord.AllowedMentions.none()
Amount = app_commands.Range[int, 1, MAX_COINS]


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

    def __init__(self, service: EconomyService, interaction: discord.Interaction):
        super().__init__(timeout=180)
        self.service, self.origin = service, interaction
        service.views.add(self)

    def stop(self):
        self.service.views.discard(self)
        super().stop()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.origin.user.id:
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

    def __init__(self, service: EconomyService, interaction: discord.Interaction, page: int):
        super().__init__(service, interaction)
        self.page, self.pages = page, 1

    async def embed(self) -> discord.Embed:
        board = await self.service.leaderboard((self.page - 1) * PER_PAGE, PER_PAGE)
        self.pages = max(1, -(-board["total"] // PER_PAGE))
        if self.page > self.pages:
            self.page = self.pages
            board = await self.service.leaderboard((self.page - 1) * PER_PAGE, PER_PAGE)
        currency, medals = await self.service.currency(), {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = [
            f"{medals.get(entry['rank'], '**#' + str(entry['rank']) + '**')} {plain(entry['name'])} · "
            f"{currency.text(entry['balance'])}"
            for entry in board["members"]
        ]
        embed = discord.Embed(
            title="Richest members", color=COLOR,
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


class ShopPanel(Panel):
    """The shop: a menu to choose a role, then a question before anything is paid."""

    hint = "Use `/shop` to buy something yourself."

    def __init__(self, service: EconomyService, interaction: discord.Interaction):
        super().__init__(service, interaction)
        self.chosen: dict | None = None
        self.choose.options = [discord.SelectOption(label="Nothing")]  # Replaced before anybody sees it.

    async def show(self) -> discord.Embed:
        """Everything for sale. The menu only holds what this member can still get."""
        member, self.chosen = self.origin.user, None
        offers = await self.service.offers(member)
        currency = await self.service.currency()
        have = (await self.service.balance(member))["balance"]
        lines = []
        for offer in offers:
            state = [f"<@&{offer['role_id']}> · **{offer['price']:,}**"]
            if offer["days"]:
                state.append(f"for {count(offer['days'], 'day')}")
            if offer["owned"]:
                state.append("✅ yours")
            elif offer["left"] is not None:
                state.append(f"{offer['left']:,} left" if offer["left"] else "sold out")
            lines.append(" · ".join(state) + (f"\n-# {offer['description']}" if offer["description"] else ""))
        embed = discord.Embed(
            title="Shop", color=COLOR, description="\n".join(lines)[:4096] or "There is nothing for sale yet."
        )
        embed.add_field(name="You have", value=currency.text(have))
        self.clear_items()
        self.offers = {str(o["role_id"]): o for o in offers if not o["owned"] and o["left"] != 0}
        if self.offers:
            self.choose.options = [
                discord.SelectOption(
                    label=offer["role"].name[:100], value=key,
                    description=(currency.plain(offer["price"])
                                 + (f" for {count(offer['days'], 'day')}" if offer["days"] else "")),
                )
                for key, offer in self.offers.items()
            ]
            self.add_item(self.choose)
        return embed

    @discord.ui.select(placeholder="Buy a role")
    async def choose(self, interaction: discord.Interaction, menu: discord.ui.Select):
        offer = self.chosen = self.offers[menu.values[0]]
        currency = await self.service.currency()
        have = (await self.service.balance(interaction.user))["balance"]
        lasts = f" for {count(offer['days'], 'day')}" if offer["days"] else ""
        embed = discord.Embed(
            title="Buy this role?", color=COLOR,
            description=f"{offer['role'].mention}{lasts} costs {currency.text(offer['price'])}.\n"
                        f"You have {currency.text(have)}.",
        )
        self.clear_items().add_item(self.confirm).add_item(self.back)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Buy", style=discord.ButtonStyle.primary)
    async def confirm(self, interaction: discord.Interaction, _):
        offer, self.chosen = self.chosen, None
        if offer is None:
            return  # Pressed twice.
        self.stop()
        await interaction.response.defer()
        try:
            bought = await self.service.buy(interaction.user, offer["role_id"], offer["price"], offer["days"])
        except ShopError as error:
            text = f"❌ {error.message}"
        except Exception:
            self.service.log.exception("A purchase failed.")
            text = "❌ Something went wrong. Ask staff whether your coins were taken."
        else:
            currency = await self.service.currency()
            text = f"✅ You now have {bought['role'].mention}"
            text += f" until <t:{bought['expires_at']}:f>." if bought["expires_at"] else "."
            text += f" {currency.text(bought['balance'])} left."
        try:
            await interaction.edit_original_response(content=text, embed=None, view=None)
        except discord.HTTPException:
            pass  # The message is gone. The member sees the role.

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary)
    async def back(self, interaction: discord.Interaction, _):
        await interaction.response.edit_message(embed=await self.show(), view=self)


class EconomyCog(commands.Cog):
    admin = app_commands.Group(
        name="economy-admin", description="Change coins and the shop", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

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
        who = "You have" if person.id == interaction.user.id else f"{person.mention} has"
        place = f", which is place #{found['rank']:,} on the server" if found["rank"] else ""
        await reply(interaction, f"{who} {currency.text(found['balance'])}{place}.")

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
    @app_commands.describe(page="Which page to start on")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(3, 30)
    async def richest(self, interaction: discord.Interaction, page: app_commands.Range[int, 1, 100_000] = 1):
        await interaction.response.defer(thinking=True)
        board = Board(self.service, interaction, page)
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

    @app_commands.command(name="shop", description="Buy roles with your coins")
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
        await self.service.put_item(role, price, description, days, places)
        lasts = f" for {count(days, 'day')}" if days else ""
        text = f"✅ {role.mention} costs {(await self.service.currency()).text(price)}{lasts}."
        problems = (await self.service.overview())["problems"]
        await reply(interaction, "\n".join([text, *(f"⚠️ {problem}" for problem in problems)])[:2000])

    @admin.command(name="unsell", description="Take a role out of the shop. Members who bought it keep it")
    @app_commands.describe(role="The role")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def unsell(self, interaction: discord.Interaction, role: discord.Role):
        await self.service.remove_item(role.id)
        await reply(interaction, f"✅ {role.mention} is no longer for sale.")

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
    async def on_message(self, message: discord.Message):
        person = message.author
        if message.guild is None or person.bot or message.webhook_id or not hasattr(person, "roles"):
            return
        if message.type in (discord.MessageType.default, discord.MessageType.reply):
            try:
                await self.service.chatted(message)
            except ShopError:
                pass  # The plugin is stopping.
