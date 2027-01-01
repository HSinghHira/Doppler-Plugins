"""Games against the house: choose a bet, play, and play again."""

import asyncio

import discord

from .. import canvas, money
from ..catalog import GAMES
from ..errors import GameError
from ..fun import BASE
from ..pictures import times
from ..screen import GREEN, GREY, Button, Menu, Screen
from .session import Session

BET, PLAY, MOVIE, OVER = "bet", "play", "movie", "over"


class Table(Session):
    """A round goes from BET to PLAY, maybe to MOVIE while the result is shown, and to OVER.

    `free` rounds have no coins. They start with 100, so that amounts are multipliers in hundredths.
    """

    multiplied = True       # Whether the multiplier says something about a win.

    def __init__(self, service, key, owner, stake: int = 0):
        super().__init__(service, key, owner)
        self.stake, self.free = stake, False
        self.phase, self.bet, self.paid, self.detail = BET, None, 0, ""

    # ---------------------------------------------------------- for the games

    def options(self) -> list[Menu]:
        """Menus to choose from before the round."""
        return []

    async def choose(self, action: str, value: str):
        """One of those menus was used."""

    async def begin(self, interaction):
        """The bet is taken. Show the first picture, or end the round right away."""
        raise NotImplementedError

    async def playing(self) -> Screen:
        """While the round is running."""
        raise NotImplementedError

    async def move(self, interaction, action: str, value: str):
        """A press while the round is running."""

    async def result(self) -> Screen:
        """The picture and text after the round."""
        raise NotImplementedError

    async def leave(self):
        """Nobody plays on. End the round in the way that is fair."""
        await self.bank.refund(self.bet, "Nobody played on")
        self.paid = self.bet.stake

    def cover(self) -> bytes:
        return canvas.file(f"covers/{self.game}")

    @property
    def cost(self) -> int:
        """What a round costs, which is more than the bet when there are several."""
        return self.stake

    # ---------------------------------------------------------------- choosing

    @property
    def busy(self) -> bool:
        return self.phase == PLAY

    async def prepare(self, stake: int | None):
        """The first bet: what was typed, or the usual one."""
        config = await self.service.config()
        self.free = not config.gambling
        self.bank = self.service.fun if self.free else self.service.bank
        if self.free:
            self.stake = BASE
            return
        balance = await self.service.economy.balance(self.owner)
        self.stake = stake if stake is not None else min(config.bet_first, config.highest(self.game))
        if stake is None and config.bet_min <= balance < self.stake:
            self.stake = balance

    async def screen(self) -> Screen:
        if self.phase == PLAY:
            return await self.playing()
        if self.phase in (MOVIE, OVER):
            screen = await self.result()
            screen.rows += self.again(await self.service.currency())
            return screen
        return await self.choosing()

    async def choosing(self) -> Screen:
        if self.free:
            text = "\n\n".join(filter(None, (GAMES[self.game].explain(False), await self.summary(None))))
            return Screen(self.game, text, await asyncio.to_thread(self.cover), [
                *self.options(), [Button("play", self.play_label(), GREEN, "▶️", off=not self.ready())],
            ], await self.have(), alt=f"{GAMES[self.game].name}: ready to play")
        currency, config = await self.service.currency(), await self.service.config()
        balance = await self.service.economy.balance(self.owner)
        room = await self.bank.room(self.owner, config)
        below = f"You have {currency.plain(balance)} · Bets from {config.bet_min:,} to {config.highest(self.game):,}"
        if room is not None:
            below += f" · You can still lose {room:,} today"
        text = f"{GAMES[self.game].rules}\n\n{await self.summary(currency)}"
        return Screen(self.game, text, await asyncio.to_thread(self.cover), [
            *self.options(),
            [Button("play", self.play_label(), GREEN, "▶️", off=self.cost > balance or not self.ready()),
             Button("half", "½"), Button("double", "2×"), Button("bet", "Change bet", emoji="✏️")],
        ], f"🔞 For adults only · {below}", alt=f"{GAMES[self.game].name}: choose your bet")

    async def summary(self, currency) -> str:
        return "" if self.free else f"Your bet: {currency.text(self.stake)}"

    def play_label(self) -> str:
        return "Play"

    def ready(self) -> bool:
        return True

    def again(self, currency) -> list:
        if self.free:
            row = [Button("play", "Play again", GREEN, "🔁")]
            return [[*row, Button("table", "Options", GREY, "⚙️")] if self.options() else row]
        return [[Button("play", f"Again for {currency.plain(self.cost)}"[:80], GREEN, "🔁"),
                 Button("table", "Change bet", GREY, "✏️")]]

    async def act(self, interaction, action, value):
        if self.phase == PLAY:
            return await self.move(interaction, action, value)
        if self.phase == MOVIE:
            raise GameError("Wait for the result.")
        if self.free is (await self.service.config()).gambling:
            # Staff changed it since. Nobody should bet coins with a button that was free when they saw it.
            self.phase = BET
            await self.prepare(None)
            await self.restart()
            return await self.show(interaction)
        if action == "play":
            return await self.play(interaction)
        if action == "table":
            self.phase = BET
        elif self.free and action in ("bet", "half", "double"):
            raise GameError("There are no bets on this server.")
        elif action == "bet":
            async def typed(answer, text):
                self.stake = await self.read(text)
                await self.show(answer)

            return await interaction.response.send_modal(self.ask(
                "Your bet", "How much?", typed, value=str(self.stake), hint="250, 2.5k, half or all", most=15))
        elif action in ("half", "double"):
            config = await self.service.config()
            wanted = self.stake // 2 if action == "half" else self.stake * 2
            self.stake = max(config.bet_min, min(config.highest(self.game), wanted))
        elif action in {menu.action for menu in self.options()}:
            await self.choose(action, value)
        await self.show(interaction)

    async def restart(self):
        """Forget what was bet on, because it was worth something else."""

    async def read(self, text: str) -> int:
        """A bet that was typed, checked right away."""
        config = await self.service.config()
        balance = await self.service.economy.balance(self.owner)
        stake = money.amount(text, balance, config.highest(self.game))
        await self.bank.check(self.owner, self.game, stake, config)
        return stake

    # ----------------------------------------------------------------- playing

    async def play(self, interaction):
        """Take the bet and start, as the answer to a press or a command."""
        await self.service.may_start(self.owner, self.game, self)
        if not self.ready():
            raise GameError("Choose what to bet on first.")
        self.bet = await self.bank.open(self.owner, self.game, self.cost)
        self.phase, self.paid, self.detail = PLAY, 0, ""
        self.service.note_start(self.owner)
        try:
            await self.begin(interaction)
        except BaseException:
            if self.bet.open:
                await self.bank.refund(self.bet, "Something went wrong")
                self.phase = BET
            raise

    async def settle(self, hundredths: int, detail: str):
        """End the round with a multiplier."""
        await self.pay(self.bet.stake * hundredths // 100, detail)

    async def pay(self, payout: int, detail: str):
        self.detail = detail
        self.paid = await self.bank.settle(self.bet, payout, detail)
        self.phase = OVER

    async def finish(self, interaction=None):
        """Show the result and tell others about a large win."""
        await self.show(interaction)
        await self.tell()

    async def tell(self):
        if not self.free:
            await self.service.celebrate(self.owner, self.game, self.paid, self.bet.stake, self.detail)

    async def reveal(self, interaction, movie, alt: str):
        """Show an animation, and the result once it is over. The bet is settled already."""
        if not (await self.service.config()).movies:
            return await self.finish(interaction)
        data, seconds = await asyncio.to_thread(movie)
        self.phase = MOVIE
        currency = await self.service.currency()
        text = self.head(currency)
        try:
            await self.show(interaction, Screen(self.game, text, data, [], alt=alt))
        except discord.HTTPException:
            self.phase = OVER
            raise

        async def later():
            await asyncio.sleep(seconds)
            async with self.lock:
                self.phase = OVER
                await self.update()
            await self.tell()

        self.start_task(later())
        return None

    async def expire(self):
        if self.phase == PLAY:
            async with self.lock:
                if self.phase == PLAY:
                    await self.leave()
                    self.phase = OVER
        await self.close()

    async def abandon(self):
        if self.bet is not None:
            await self.bank.refund(self.bet, "The bot restarted")

    # ------------------------------------------------------------------- words

    def who(self) -> str:
        return f"**{money.plain(self.owner.display_name)}**"

    async def verdict(self) -> str:
        """Won, lost or even, in one line."""
        if self.free:
            if self.paid == self.bet.stake:
                return f"🤝 No win and no loss for {self.who()}."
            if self.paid < self.bet.stake:
                return f"{self.who()} does not win this time."
            return f"🎉 {self.who()} wins" + (f" with **{self.amount(self.paid)}**!" if self.multiplied else "!")
        currency = await self.service.currency()
        change = self.paid - self.bet.stake
        if change > 0:
            return f"🎉 {self.who()} wins {currency.text(change)}!"
        if change == 0:
            return f"🤝 {self.who()} gets the bet back."
        if self.paid:
            return f"{self.who()} gets {currency.text(self.paid)} back and loses {currency.text(-change)}."
        return f"{self.who()} loses {currency.text(-change)}."

    async def have(self) -> str:
        if self.free:
            row = await self.store.total(self.owner.id, self.game)
            if row is None:
                return "Just for fun"
            words = [f"{row['won']:,} of {row['played']:,} won", f"{row['streak']:,} in a row",
                     f"longest streak {row['longest']:,}"]
            return " · ".join(words + [f"best {times(row['times'])}"] * bool(self.multiplied and row["times"]))
        currency = await self.service.currency()
        return f"You have {currency.plain(await self.service.economy.balance(self.owner))} now"

    def tone(self) -> str:
        return "won" if self.paid > self.bet.stake else "push" if self.paid == self.bet.stake else "lost"

    def head(self, currency, words: str = "Bet:") -> str:
        """Who plays, and for how much."""
        return self.who() if self.free else f"{self.who()} · {words} {currency.text(self.bet.stake)}"

    def amount(self, value: int) -> str:
        """Coins, or the multiplier that stands for them."""
        return times(value * 100 // self.bet.stake) if self.free else f"{value:,}"

    def out(self, currency, value: int) -> str:
        """For the button that ends a round while it goes well."""
        return f"Stop with {self.amount(value)}" if self.free else f"Cash out {currency.plain(value)}"

    @property
    def stop(self) -> str:
        return "🏁" if self.free else "💰"

    async def most(self) -> int:
        """The highest win, or 0 when there is none."""
        return 0 if self.free else (await self.service.config()).win_max

    def worth(self, hundredths: int, stake: int) -> str:
        """For pictures: a multiplier and what it makes of the bet."""
        if self.free:
            return times(hundredths)
        return f"{times(hundredths)} · {stake * hundredths // 100:,}"
