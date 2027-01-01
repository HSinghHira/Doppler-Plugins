"""Hangman in Discord, alone or with everybody in the channel."""

import asyncio

from .. import canvas, money, scenes
from ..errors import GameError
from ..rules import hangman
from ..screen import BLUE, GREEN, GREY, RED, Button, Menu, Screen
from .session import Session

SETUP, GUESSING, OVER = "setup", "guessing", "over"
CATEGORIES = {
    "animals": "Animals", "food": "Food and drink", "countries": "Countries", "jobs": "Jobs", "home": "At home",
    "nature": "Nature", "sports": "Sports", "technology": "Technology",
}
WHO = {"all": ("Everybody guesses", "Anybody in the channel can help"), "me": ("Only I guess", "Nobody else can press")}


class HangmanGame(Session):
    game = "hangman"
    patient = True      # Several members guess at the same time.

    def __init__(self, service, key, owner):
        super().__init__(service, key, owner)
        self.phase, self.category, self.who = SETUP, "all", "all"
        self.round: hangman.Hangman | None = None
        self.topic, self.said = "", ""
        self.players: dict[int, object] = {}    # Everybody who guessed.
        self.helped: set[int] = set()           # Those who got something right.
        self.rewards: dict[int, int] = {}

    def may_press(self, member, action):
        if self.who == "all" and (self.phase == GUESSING and action != "stop" or
                                  self.phase == OVER and action == "again"):
            return None
        return super().may_press(member, action)

    async def act(self, interaction, action, value):
        if self.phase == GUESSING:
            return await self._guess(interaction, action)
        if action == "category" and (value == "all" or value in CATEGORIES):
            self.category = value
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
        self.topic, word = self.service.word(self.category)
        self.round, self.phase, self.said = hangman.Hangman(word), GUESSING, ""
        self.players, self.helped, self.rewards = {}, set(), {}
        self.service.note_start(self.owner)
        try:
            await self.show(interaction)
        except BaseException:
            self.phase = before
            raise

    async def _guess(self, interaction, action):
        member, game = interaction.user, self.round
        if action == "stop":
            await self._end()
            self.said = f"{self._name(member)} gave up."
            return await self.show(interaction)
        if action == "word":
            async def typed(answer, text):
                if self.phase != GUESSING:
                    raise GameError("This word has been solved already.")
                if not any(character.upper() in hangman.ALPHABET for character in text):
                    raise GameError("Write a word.")
                right = game.whole(text)
                self._note(answer.user, right, f"“{money.plain(text[:40])}”" + ("!" if right else " is wrong."))
                await self._go_on(answer)

            return await interaction.response.send_modal(self.ask("Guess the word", "What is it?", typed, most=40))
        letter = action[1:]
        try:
            right = game.letter(letter)
        except ValueError:
            raise GameError("Somebody has tried that letter already.") from None
        self._note(member, right, f"{letter} is {'right' if right else 'not in it'}.")
        return await self._go_on(interaction)

    def _word(self) -> str:
        return self.round.word.title() if self.topic == "countries" else self.round.word.capitalize()

    @staticmethod
    def _name(member) -> str:
        return f"**{money.plain(member.display_name)}**"

    def _note(self, member, right: bool, words: str):
        self.players[member.id] = member
        if right:
            self.helped.add(member.id)
        self.said = f"{'✅' if right else '❌'} {self._name(member)}: {words}"

    async def _go_on(self, interaction):
        if self.round.over:
            await self._end()
        await self.show(interaction)

    async def _end(self):
        self.phase, game, config = OVER, self.round, await self.service.config()
        detail = f"{'Solved' if game.solved else 'Not solved'}: {self._word()}, {game.misses} mistakes"
        for member in self.players.values():
            won = game.solved and member.id in self.helped
            await self.store.add(member.id, self.game, "won" if won else "push" if game.solved else "lost", detail)
            await self.store.count(member.id, self.game, won=won, lost=not game.solved)
            if won and config.hangman_coins:
                paid = await self.bank.reward(member, self.game, config.hangman_coins, config.trivia_day,
                                              f"Solved {self._word()}")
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
        config, counts = await self.service.config(), {key: len(found) for key, found in hangman.words().items()}
        text = f"Guess the word letter by letter. Each mistake pops a balloon, and there are {hangman.MISTAKES}."
        if config.hangman_coins:
            coins = (await self.service.currency()).text(config.hangman_coins)
            text += f"\nEverybody who helps to solve it gets {coins}."
        rows = [
            Menu("category", "What kind of word?", (("all", "Any word", f"{sum(counts.values())} words"), *(
                (key, name, f"{counts[key]} words") for key, name in CATEGORIES.items())), self.category),
            Menu("who", "Who guesses?", tuple((key, *words) for key, words in WHO.items()), self.who),
            [Button("start", "Start", GREEN, "▶️")],
        ]
        return Screen(self.game, text, await asyncio.to_thread(canvas.file, "covers/hangman"), rows,
                      alt="Hangman: choose what kind of word")

    async def _picture(self):
        return await asyncio.to_thread(scenes.hangman, self.round, self.round.word, CATEGORIES[self.topic])

    async def _guessing(self):
        game = self.round
        left = hangman.MISTAKES - game.misses
        whom = "Everybody can guess." if self.who == "all" else f"{self._name(self.owner)} guesses."
        text = f"{whom} {left} balloon{'s' * (left != 1)} left.\n{self.said or 'Which letter is first?'}"
        letters = [Button(f"l{letter}", letter, (GREEN if letter in game.word else RED) if letter in game.guessed else
                          GREY, off=letter in game.guessed) for letter in hangman.ALPHABET]
        rows = [*(letters[at:at + 5] for at in range(0, 25, 5)),
                [letters[25], Button("word", "Guess the word", BLUE, "💡"), Button("stop", "Give up", RED, "🏳️")]]
        shown = " ".join(character or "_" for character in game.shown)
        return Screen(self.game, text, await self._picture(), rows, alt=f"{CATEGORIES[self.topic]}: {shown}")

    async def _result(self):
        game, word, lines = self.round, self._word(), [self.said] if self.said else []
        lines.append(f"🎈 Solved! The word is **{word}**." if game.solved else
                     f"All balloons are gone. The word was **{word}**." if game.lost else f"The word was **{word}**.")
        if self.rewards:
            currency = await self.service.currency()
            lines += [f"{self._name(self.players[user])} gets {currency.text(amount)}"
                      for user, amount in list(self.rewards.items())[:10]]
            if len(self.rewards) > 10:
                lines.append(f"and {len(self.rewards) - 10} more")
        return Screen(self.game, "\n".join(lines), await self._picture(),
                      [[Button("again", "Next word", GREEN, "🔁"), Button("setup", "Change", GREY, "✏️")]],
                      alt=f"The word: {word}")
