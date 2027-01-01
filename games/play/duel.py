"""Games for two: a challenge, the game, and a rematch. The bot can stand in for the second player."""

import asyncio

from .. import canvas, money
from ..catalog import GAMES
from ..errors import GameError
from ..screen import GREEN, GREY, RED, Button, Menu, Screen
from .session import Session

INVITE, PLAY, OVER = "invite", "play", "over"


class Duel(Session):
    """`players` holds both members. None stands for the bot, or while inviting, for anybody."""

    def __init__(self, service, key, owner, stake: int = 0, opponent=None):
        super().__init__(service, key, owner)
        self.stake, self.opponent = stake, opponent
        self.players = [owner, opponent]
        self.against_bot = False
        self.phase, self.bets = INVITE, []
        self.winner: int | None = None      # 0, 1 or None for a draw.
        self.ending = ""                    # Why it ended, when it was not by playing.

    # ---------------------------------------------------------- for the games

    def options(self) -> list[Menu]:
        """Menus for whoever invites."""
        return []

    async def choose(self, action: str, value: str):
        """One of those menus was used."""

    def begin(self):
        """Set everything up for a new game."""
        raise NotImplementedError

    async def playing(self) -> Screen:
        raise NotImplementedError

    async def move(self, interaction, action: str, value: str):
        raise NotImplementedError

    def slow(self) -> int | None:
        """Who let the time run out: 0, 1 or None for both."""
        raise NotImplementedError

    def detail(self) -> str:
        return ""

    # ------------------------------------------------------------------ inviting

    @property
    def busy(self) -> bool:
        return self.phase == PLAY

    def invited(self):
        return [self.opponent] if self.opponent and self.phase == INVITE else []

    def name(self, side: int) -> str:
        player = self.players[side]
        return f"**{money.plain(player.display_name)}**" if player else "**The bot**"

    def side(self, member) -> int | None:
        return next((side for side, player in enumerate(self.players) if player and player.id == member.id), None)

    def may_press(self, member, action):
        if self.phase == INVITE:
            if action == "accept":
                if member.id == self.owner.id:
                    return "Somebody else has to accept."
                if self.opponent and member.id != self.opponent.id:
                    return f"This challenge is for {money.plain(self.opponent.display_name)}."
                return None
            if action == "decline" and self.opponent and member.id == self.opponent.id:
                return None
            return None if member.id == self.owner.id else "Only whoever started this can change it."
        return None if self.side(member) is not None else "You are not part of this game. Start your own with `/game`."

    async def screen(self) -> Screen:
        if self.phase == PLAY:
            return await self.playing()
        if self.phase == OVER:
            screen = await self.playing()
            screen.text = await self.verdict()
            screen.below = ""
            screen.rows = [[Button("again", "Rematch", GREEN, "🔁")]]
            return screen
        return await self.inviting()

    async def inviting(self) -> Screen:
        currency = await self.service.currency()
        whom = self.opponent.mention if self.opponent else "anybody"
        text = f"{self.name(0)} challenges {whom}!\n-# {GAMES[self.game].rules}"
        if self.stake:
            text += f"\n\nEach puts in {currency.text(self.stake)}, and the winner takes it all."
        buttons = [Button("accept", "Accept", GREEN, "⚔️")]
        if not self.opponent and not self.stake:
            buttons.append(Button("bot", "Play against the bot", GREY, "🤖"))
        buttons.append(Button("decline", "Decline" if self.opponent else "Cancel", RED))
        picture = await asyncio.to_thread(canvas.file, f"covers/{self.game}")
        return Screen(self.game, text, picture, [*self.options(), buttons], self.ending,
                      alt=f"A challenge in {GAMES[self.game].name}")

    async def act(self, interaction, action, value):
        if self.phase == PLAY:
            return await self.move(interaction, action, value)
        if self.phase == OVER:
            if action == "again":
                return await self.rematch(interaction)
            return await self.show(interaction)
        if action == "accept":
            self.players[1], self.against_bot = interaction.user, False
            return await self.start(interaction)
        if action == "bot" and not self.opponent and not self.stake:
            self.players[1], self.against_bot = None, True
            return await self.start(interaction)
        if action == "decline":
            name = money.plain(interaction.user.display_name)
            self.ending = f"{name} said no." if interaction.user.id != self.owner.id \
                else "The challenge was taken back."
            self.closed = True
            self.service.forget(self)
            screen = await self.inviting()
            screen.rows = []
            return await self.show(interaction, screen)
        await self.choose(action, value)
        return await self.show(interaction)

    async def rematch(self, interaction):
        """Against the bot right away. Between members, the other one has to accept."""
        if self.against_bot:
            return await self.start(interaction)
        side = self.side(interaction.user)
        self.owner, self.opponent = self.players[side], self.players[1 - side]
        self.players = [self.owner, self.opponent]
        self.phase, self.ending = INVITE, ""
        return await self.show(interaction)

    # ------------------------------------------------------------------- playing

    async def start(self, interaction):
        for player in filter(None, self.players):
            await self.service.may_start(player, self.game, self)
        if self.stake and not (await self.service.config()).stakes:
            raise GameError("Members cannot play each other for coins any more.")
        bets = []
        try:
            if self.stake:
                for player in self.players:
                    try:
                        bets.append(await self.bank.open(player, self.game, self.stake))
                    except GameError as error:
                        raise GameError(f"{money.plain(player.display_name)}: {error.message}") from None
            for player in filter(None, self.players):
                self.service.note_start(player)
            self.bets, self.phase, self.winner, self.ending = bets, PLAY, None, ""
            self.begin()
            await self.show(interaction)
        except BaseException:
            for bet in bets:
                await self.bank.refund(bet, "Something went wrong")
            self.phase = INVITE
            raise

    async def end(self, winner: int | None, ending: str = ""):
        """Pay the winner and count the game for both."""
        self.phase, self.winner, self.ending = OVER, winner, ending
        for side, player in enumerate(self.players):
            if player is None:
                continue
            other = self.players[1 - side]
            against = f"Against {other.display_name if other else 'the bot'}"
            detail = ". ".join(filter(None, (against, self.detail(), ending)))
            if self.bets:
                back = self.stake if winner is None else 2 * self.stake if winner == side else 0
                await self.bank.settle(self.bets[side], back, detail, capped=False)
            else:
                result = "push" if winner is None else "won" if winner == side else "lost"
                await self.store.add(player.id, self.game, result, detail)
                await self.store.count(player.id, self.game, won=result == "won", lost=result == "lost")
        self.bets = []

    async def verdict(self) -> str:
        words = f"{self.ending}\n" if self.ending else ""
        if self.winner is None:
            return f"{words}🤝 {self.name(0)} and {self.name(1)}: nobody wins."
        text = f"{words}🏆 {self.name(self.winner)} wins against {self.name(1 - self.winner)}!"
        if self.stake:
            text += f" That brings {(await self.service.currency()).text(2 * self.stake)}."
        return text

    async def expire(self):
        async with self.lock:
            if self.phase == PLAY:
                late = self.slow()
                if late is None:
                    for bet in self.bets:
                        await self.bank.refund(bet, "Nobody played on")
                    self.bets = []
                    self.phase, self.winner, self.ending = OVER, None, "Nobody played on."
                else:
                    await self.end(1 - late, f"{self.name(late)} took too long.")
            elif self.phase == INVITE:
                self.ending = "Nobody accepted in time."
        await self.close()

    async def abandon(self):
        for bet in self.bets:
            await self.bank.refund(bet, "The bot restarted")
