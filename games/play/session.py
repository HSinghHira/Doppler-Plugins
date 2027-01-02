"""What all games have in common: one message that changes, whose turn it is, and what happens when nobody plays on."""

import asyncio
import time

import discord

from ..errors import GameError
from ..screen import NOBODY, Form, Screen

IDLE = 180      # Seconds without a press. Discord lets the bot change a message for 15 minutes after the last one.
IN_ROOM = 600   # In a game room, there is more time.


class Posted:
    """Stands in for an interaction when the bot posted the message by itself."""

    def __init__(self, message):
        self._message = message

    async def edit_original_response(self, **changes):
        await self._message.edit(**changes)


class Session:
    game = ""
    patient = False     # Whether a press waits for the one before it.

    def __init__(self, service, key: str, owner):
        self.service, self.key, self.owner = service, key, owner
        self.bank, self.store, self.rng = service.bank, service.store, service.rng
        self.log = service.log
        self.lock = asyncio.Lock()
        self.touched = time.monotonic()
        self.origin: discord.Interaction | None = None    # Its token is what changes the message.
        self.private = False
        self.room: discord.TextChannel | None = None    # Where to post it, when that is not where it was asked for.
        self.channel_id, self.idle = 0, IDLE
        self.closed = False
        self.task: asyncio.Task | None = None

    # ---------------------------------------------------------- for the games

    async def screen(self) -> Screen:
        raise NotImplementedError

    async def act(self, interaction, action: str, value: str):
        """A press by somebody who may. Called one after the other."""
        raise NotImplementedError

    def may_press(self, member, action: str) -> str | None:
        """Why this member cannot press that, or None."""
        if member.id == self.owner.id:
            return None
        return "This is somebody else's game. Start your own with `/game`."

    async def expire(self):
        """Nobody played on for a while."""
        await self.close()

    async def abandon(self):
        """The plugin stops. Bets that are still running have to go back."""

    @property
    def busy(self) -> bool:
        """Whether the owner has to finish this before starting another one."""
        return False

    # ------------------------------------------------------------- the message

    async def _render(self, screen: Screen | None = None):
        return (screen or await self.screen()).view(self.key, self.service.logos.ready)

    async def open(self, interaction: discord.Interaction, screen: Screen | None = None):
        """Post the message, as the answer to a command or a button elsewhere."""
        view, file = await self._render(screen)
        options = {"file": file} if file else {}
        mentions = discord.AllowedMentions(users=self.invited())
        if self.room is None:
            await interaction.response.send_message(
                view=view, ephemeral=self.private, allowed_mentions=mentions, **options)
            self.origin = interaction
        else:
            try:
                self.origin = Posted(await self.room.send(view=view, allowed_mentions=mentions, **options))
            except (discord.HTTPException, OSError) as error:
                raise GameError(f"The game could not be posted in {self.room.mention} ({type(error).__name__}).",
                                502) from error
        self.touched = time.monotonic()

    def invited(self) -> list:
        """Whom the first message notifies."""
        return []

    async def show(self, interaction: discord.Interaction | None = None, screen: Screen | None = None):
        """Change the message, as the answer to a press or by itself. The first time, post it."""
        if self.origin is None:
            return await self.open(interaction, screen)
        view, file = await self._render(screen)
        attachments = [file] if file else []
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.edit_message(view=view, attachments=attachments, allowed_mentions=NOBODY)
            self.origin = interaction
        else:
            await self.origin.edit_original_response(view=view, attachments=attachments, allowed_mentions=NOBODY)
        return None

    async def update(self, screen: Screen | None = None):
        """Change the message by itself. The game goes on when Discord does not take it."""
        if self.origin is None:
            return
        try:
            await self.show(None, screen)
        except (discord.HTTPException, OSError, TimeoutError) as error:
            self.log.info("A message of a game could not be changed (%s).", type(error).__name__)

    async def press(self, interaction: discord.Interaction, action: str, value: str):
        if problem := self.may_press(interaction.user, action):
            raise GameError(problem)
        if self.lock.locked() and not self.patient:
            raise GameError("One moment, the last press is still being handled.")
        async with self.lock:
            if self.closed:
                raise GameError("This game is over.")
            self.touched = time.monotonic()
            await self.act(interaction, action, value)

    def ask(self, title: str, label: str, done, **options) -> Form:
        """A form whose answer counts like a press."""
        async def answered(interaction, text: str):
            async with self.lock:
                if self.closed:
                    raise GameError("This game is over.")
                self.touched = time.monotonic()
                await done(interaction, text)

        return Form(self.service, title, label, answered, **options)

    def start_task(self, work):
        self.task = asyncio.create_task(self._guard(work), name=f"games:{self.key}")

    async def _guard(self, work):
        try:
            await work
        except Exception:
            self.log.exception("A game of %s stopped by itself. Its bets go back.", self.game)
            await self.abandon()
            await self.close()

    async def close(self):
        """Take the buttons away. The result stays."""
        if self.closed:
            return
        self.closed = True
        self.service.forget(self)
        screen = await self.screen()
        screen.rows = []
        await self.update(screen)
