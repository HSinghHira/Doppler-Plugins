"""Word Guess in Discord: with everybody in the channel, alone, or the word of the day."""

import asyncio
import time

from .. import canvas, money, scenes
from ..errors import GameError
from ..rules import wordguess
from ..screen import BLUE, GREEN, GREY, NOBODY, RED, Button, Menu, Screen
from ..store import DAY
from .session import Session

SETUP, GUESSING, OVER = "setup", "guessing", "over"
WHO = {"all": ("Everybody guesses", "Anybody in the channel can help"), "me": ("Only I guess", "Nobody else can press")}


def today() -> int:
    """Days are counted in UTC."""
    return int(time.time()) // DAY


class WordGuessGame(Session):
    game = "wordguess"
    patient = True      # Several members guess at the same time.

    def __init__(self, service, key, owner):
        super().__init__(service, key, owner)
        self.phase, self.who, self.said = SETUP, "all", ""
        self.round: wordguess.WordGuess | None = None
        self.players: dict[int, object] = {}    # Everybody who guessed.
        self.rewards: dict[int, int] = {}

    def may_press(self, member, action):
        if action == "daily" and self.phase != GUESSING:
            return None
        if self.who == "all" and (self.phase == GUESSING and action != "stop" or
                                  self.phase == OVER and action == "again"):
            return None
        return super().may_press(member, action)

    async def act(self, interaction, action, value):
        if action == "daily" and self.phase != GUESSING:
            return await self.service.daily(interaction)
        if self.phase == GUESSING:
            if action == "stop":
                await self._end()
                self.said = f"{self._name(interaction.user)} gave up."
            elif action == "guess":
                return await self._ask(interaction)
        elif action == "who" and value in WHO:
            self.who = value
        elif action == "setup":
            self.phase = SETUP
        elif action in ("start", "again"):
            self.owner = interaction.user
            return await self._start(interaction)
        return await self.show(interaction)

    async def _start(self, interaction):
        await self.service.may_start(self.owner, self.game, self)
        before = self.phase
        self.round, self.phase, self.said = wordguess.WordGuess(self.service.secret()), GUESSING, ""
        self.players, self.rewards = {}, {}
        self.service.note_start(self.owner)
        try:
            await self.show(interaction)
        except BaseException:
            self.phase = before
            raise

    async def _ask(self, interaction):
        game = self.round

        async def typed(answer, text):
            if self.phase != GUESSING or self.round is not game:
                raise GameError("This word is over already.")
            if problem := game.problem(text):
                raise GameError(problem)
            game.guess(text)
            self.players[answer.user.id] = answer.user
            self.said = f"{self._name(answer.user)} tried **{game.tries[-1]}**."
            await self.tried()
            if game.over:
                await self._end()
            await self.show(answer)

        number = len(game.tries) + 1
        return await interaction.response.send_modal(self.ask(
            f"Try {number} of {wordguess.TRIES}", f"A word with {wordguess.LENGTH} letters", typed,
            most=wordguess.LENGTH))

    async def tried(self):
        """Somebody tried a word."""

    @staticmethod
    def _name(member) -> str:
        return f"**{money.plain(member.display_name)}**"

    async def _end(self):
        self.phase, game, config = OVER, self.round, await self.service.config()
        detail = f"{game.answer.capitalize()}, {game.score}"
        for member in self.players.values():
            await self.store.add(member.id, self.game, "won" if game.solved else "lost", detail)
            await self.store.count(member.id, self.game, won=game.solved, lost=not game.solved)
            if game.solved and config.hangman_coins:
                paid = await self.bank.reward(member, self.game, config.hangman_coins, config.trivia_day,
                                              f"Solved {game.answer.capitalize()}")
                if paid:
                    self.rewards[member.id] = paid

    async def expire(self):
        async with self.lock:
            if self.phase == GUESSING:
                await self._end()
                self.said = "Nobody guessed any more."
        await self.close()

    # ------------------------------------------------------------------ the message

    async def screen(self):
        return await {SETUP: self._setup, GUESSING: self._guessing, OVER: self._result}[self.phase]()

    async def _setup(self):
        config = await self.service.config()
        text = f"Find the word with {wordguess.LENGTH} letters in {wordguess.TRIES} tries.\n" \
               "🟩 The letter is in the right place.\n🟨 It belongs somewhere else.\n⬛ It is not in the word.\n\n" \
               "**Word of the day:** the same word for everybody on this server. Only you see your tries, and you " \
               "can share the result without giving the word away."
        if config.hangman_coins:
            coins = (await self.service.currency()).text(config.hangman_coins)
            text += f"\nA word that is found brings {coins} to everybody who helped."
        rows = [Menu("who", "Who guesses?", tuple((key, *words) for key, words in WHO.items()), self.who),
                [Button("start", "Start", GREEN, "▶️"), Button("daily", "Word of the day", BLUE, "📅")]]
        return Screen(self.game, text, await asyncio.to_thread(canvas.file, f"covers/{self.game}"), rows,
                      alt="Word Guess: choose how to play")

    async def _picture(self):
        return await asyncio.to_thread(scenes.word_guess, self.round)

    def _alt(self) -> str:
        words = {wordguess.RIGHT: "right", wordguess.ELSEWHERE: "elsewhere", wordguess.WRONG: "wrong"}
        tried = [", ".join(f"{letter} {words[mark]}" for letter, mark in zip(
            word, wordguess.compare(word, self.round.answer), strict=True)) for word in self.round.tries]
        return "; ".join(tried) or "No try yet"

    async def _guessing(self):
        left = wordguess.TRIES - len(self.round.tries)
        whom = "Everybody can guess." if self.who == "all" else f"{self._name(self.owner)} guesses."
        text = f"{whom} {left} {'tries' if left != 1 else 'try'} left.\n{self.said or 'Which word is first?'}"
        return Screen(self.game, text, await self._picture(), [
            [Button("guess", "Guess", GREEN, "✏️"), Button("stop", "Give up", RED, "🏳️")]], alt=self._alt())

    async def _paid(self) -> list[str]:
        if not self.rewards:
            return []
        currency = await self.service.currency()
        return [f"{self._name(self.players[user])} gets {currency.text(amount)}"
                for user, amount in list(self.rewards.items())[:10]]

    def _ending(self) -> str:
        game = self.round
        if game.solved:
            words = ("Unbelievable!", "Brilliant!", "Great!", "Well done!", "Solved!", "That was close!")
            return f"🎉 {words[len(game.tries) - 1]} The word is **{game.answer}**."
        return f"The word was **{game.answer}**."

    async def _result(self):
        lines = [*([self.said] if self.said else []), self._ending(), *await self._paid()]
        return Screen(self.game, "\n".join(lines), await self._picture(), [
            [Button("again", "Next word", GREEN, "🔁"), Button("daily", "Word of the day", BLUE, "📅"),
             Button("setup", "Change", GREY, "✏️")]], alt=self._alt())


class DailyWord(WordGuessGame):
    """The same word for everybody on one day. Tries are saved, so closing the message changes nothing."""

    def __init__(self, service, key, owner):
        super().__init__(service, key, owner)
        self.private, self.who, self.day = True, "me", today()
        self.facts: dict = {}
        self.shared = False

    async def prepare(self):
        def choose(used):
            return self.rng.choice([word for word in wordguess.answers() if word not in used])

        self.round = wordguess.WordGuess(await self.store.word(self.day, choose),
                                         await self.store.tries(self.day, self.owner.id))
        self.facts = await self.store.word_player(self.owner.id, self.day)
        self.phase = OVER if self.round.over else GUESSING

    def may_press(self, member, action):
        return None if member.id == self.owner.id else "This is somebody else's game."

    async def act(self, interaction, action, value):
        if self.phase == GUESSING and action == "guess":
            return await self._ask(interaction)
        if self.phase == OVER and action == "share" and not self.shared:
            await interaction.response.send_message(self._shared(), allowed_mentions=NOBODY)
            self.shared = True
            return await self.update()
        return await self.show(interaction)

    async def tried(self):
        self.said = ""
        await self.store.save_tries(self.day, self.owner.id, self.round.tries)

    async def _end(self):
        await super()._end()
        self.facts = await self.store.word_done(self.owner.id, self.day, self.round.solved)

    def _streak(self) -> str:
        streak = self.facts["streak"]
        return f"🔥 {streak:,} day{'s' * (streak != 1)} in a row" if streak else ""

    def _shared(self) -> str:
        logo = self.service.logos.ready.get(self.game) or "🟩"
        words = " · ".join(filter(None, (f"{logo} {self._name(self.owner)}: word of the day, **{self.round.score}**",
                                         self._streak() if self.facts["streak"] > 1 else "")))
        return f"{words}\n{self.round.squares()}\n-# Try it yourself with `/game` and Word Guess."

    async def expire(self):
        """Nothing is lost, because every try is saved."""
        await self.close()

    async def _guessing(self):
        left = wordguess.TRIES - len(self.round.tries)
        text = f"**Word of the day**, <t:{self.day * DAY}:D>. {left} {'tries' if left != 1 else 'try'} left."
        return Screen(self.game, text, await self._picture(), [[Button("guess", "Guess", GREEN, "✏️")]],
                      self._streak() or "Your tries are saved, so you can come back later", alt=self._alt())

    async def _result(self):
        facts, lines = self.facts, [self._ending(), *await self._paid()]
        lines.append(f"The next word comes <t:{(self.day + 1) * DAY}:R>.")
        below = f"{facts['solved']:,} of {facts['played']:,} days solved · longest streak {facts['longest']:,}"
        return Screen(self.game, "\n".join(lines), await self._picture(), [
            [Button("share", "Shared" if self.shared else "Share without the word", BLUE, "📣", off=self.shared)]],
            " · ".join(filter(None, (self._streak(), below))), alt=self._alt())
