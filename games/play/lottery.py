"""Buying lottery tickets in Discord. The draw itself is in lottery.py, because it also happens when nobody looks."""

import asyncio

from .. import money, scenes
from ..canvas import GOLD, WHITE
from ..errors import GameError
from ..screen import BLUE, GREEN, GREY, Button, Screen, reply
from .session import Session

COUNTS = (1, 5, 10)


class LotteryBooth(Session):
    game = "lottery"
    patient = True

    async def prepare(self, stake):
        """The price is the same for everybody, so there is no bet."""

    def ready(self):
        return False

    def may_press(self, member, action):
        return None     # Everybody buys for themselves.

    async def act(self, interaction, action, value):
        if action[:1] == "b" and action[1:] in map(str, COUNTS):
            return await self._buy(interaction, int(action[1:]))
        if action == "other":
            async def typed(answer, text):
                count = money.amount(text, 0, 0)
                if not count:
                    raise GameError("Write a number.")
                await self._buy(answer, count)

            return await interaction.response.send_modal(self.ask("Buy tickets", "How many?", typed, hint="25", most=6))
        if action == "mine":
            return await reply(interaction, await self._mine(interaction.user))
        return await self.show(interaction)

    async def _buy(self, interaction, count: int):
        have = await self.service.lottery.buy(interaction.user, count)
        await self.show(interaction)
        if not (await self.service.config()).gambling:
            return await reply(interaction, "🎟️ You have a ticket for the next draw. Good luck!")
        tickets = f"{count:,} ticket{'s' * (count != 1)}"
        await reply(interaction, f"🎟️ You bought {tickets} and have {have:,} now. Good luck!")

    async def _mine(self, member) -> str:
        have, total = await self.service.lottery.share(member)
        if not have:
            return "You have no tickets for the next draw yet."
        if (await self.service.lottery.describe())["free"]:
            return f"🎟️ You have a ticket. {total:,} member{'s take' if total != 1 else ' takes'} part so far."
        return f"🎟️ You have {have:,} of {total:,} tickets. The first prize is yours with a chance of " \
               f"{100 * have / total:.1f}%."

    async def screen(self):
        now, config = await self.service.lottery.describe(), await self.service.config()
        currency = await self.service.currency()
        free, paid = now["free"], config.gambling
        lines = ["Every member can have one free ticket, and up to three win." if free else
                 "70% of the pot go to the first prize, 20% to the second and 10% to the third. "
                 "Everybody can win once per draw."]
        if now["due"]:
            lines.append(f"\n⏳ The draw is <t:{now['due']}:R>.")
        else:
            hours = f"{config.draw_hours} hour{'s' * (config.draw_hours != 1)}"
            lines.append(f"\nThe draw is {hours} after the first ticket.")
        if now["last"]:
            lines.append("**Last winners:** " + " · ".join(
                f"{sign} {money.plain(winner['name'])}" + (f" {currency.text(winner['prize'])}" if winner["prize"]
                                                          else "")
                for sign, winner in zip("🥇🥈🥉", now["last"], strict=False)))
        members = f" from {now['members']:,} member{'s' * (now['members'] != 1)}" if now["members"] else ""
        facts = [("In the pot", f"{now['pot']:,}", GOLD), ("Tickets", f"{now['tickets']:,}{members}", WHITE),
                 ("One ticket", f"{config.ticket_price:,}", WHITE)]
        if free:
            facts = [("Tickets", f"{now['tickets']:,}", GOLD), ("Winners", "Up to 3", WHITE),
                     ("One ticket", "Free", WHITE)]
        get = [Button("b1", "Get my free ticket", GREEN, "🎟️")] if not paid else [*(
            Button(f"b{count}", f"{count} for {count * config.ticket_price:,}", GREEN, "🎟️",
                   off=count > config.ticket_most) for count in COUNTS), Button("other", "More…", GREY, "✏️")]
        rows = [get, [Button("mine", "My tickets", BLUE), Button("look", "Refresh", GREY, "🔄")]]
        return Screen(self.game, "\n".join(lines), await asyncio.to_thread(scenes.lottery, facts), rows,
                      "A draw needs at least two members" if free else
                      "🔞 For adults only · If only one member takes part, they get their coins back",
                      alt=f"{now['tickets']:,} tickets so far" if free else
                      f"{now['pot']:,} in the pot from {now['tickets']:,} tickets")
