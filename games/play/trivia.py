"""Trivia in Discord. Everybody in the channel can answer."""

import asyncio
import time
from dataclasses import dataclass

from .. import canvas, money
from ..catalog import GAMES
from ..errors import GameError
from ..questions import CATEGORIES
from ..screen import GREEN, GREY, RED, Button, Menu, Screen, reply
from .session import Session

SETUP, ASKING, SHOWING, OVER = "setup", "asking", "showing", "over"
LENGTHS = (3, 5, 10, 15)
PAUSE = 6               # Seconds to read the answer.
AFTER_ANSWER = 7        # Seconds others have left once somebody has answered.
LONGEST = 800           # Seconds for a whole quiz.
MAX_PLAYERS = 100
LETTERS = "ABCD"


@dataclass
class Player:
    member: object
    points: int = 0
    right: int = 0
    answer: int | None = None
    gained: int = 0


class TriviaQuiz(Session):
    game = "trivia"
    patient = True      # Several members answer at the same time.

    def __init__(self, service, key, owner):
        super().__init__(service, key, owner)
        self.phase, self.category, self.length = SETUP, "all", 5
        self.players: dict[int, Player] = {}
        self.questions: list = []
        self.at, self.asked, self.until, self.ends = 0, 0.0, 0.0, 0
        self.rewards: dict[int, int] = {}
        self.seconds = 20
        self._hurry = asyncio.Event()

    # ---------------------------------------------------------- for other quizzes

    about = "Everybody in the channel can answer, once per question. Right answers give 100 points, and up to 50 " \
            "more for being fast."
    plural = "questions"

    def groups(self) -> dict[str, tuple[str, int]]:
        """What to choose from: names and how many questions each has. The first one is the usual one."""
        found = self.service.categories()
        return {"all": ("All categories", sum(found.values())),
                **{key: (CATEGORIES[key], count) for key, count in found.items()}}

    def draw(self) -> list:
        return self.service.draw(self.category, self.length)

    def topic(self, question) -> str:
        return CATEGORIES[question.category]

    async def picture(self, question) -> bytes:
        return await asyncio.to_thread(canvas.file, f"questions/{question.category}")

    # -------------------------------------------------------------------- presses

    @property
    def busy(self):
        return self.phase in (ASKING, SHOWING)

    def may_press(self, member, action):
        if self.phase == ASKING and action[:1] == "a":
            return None
        if self.phase == OVER and action == "again":
            return None
        return super().may_press(member, action)

    async def act(self, interaction, action, value):
        if self.phase == ASKING and action[:1] == "a" and action[1:].isdigit():
            return await self._answer(interaction, int(action[1:]))
        if self.phase in (ASKING, SHOWING):
            if action != "stop":
                raise GameError("The time for this question is over.")
            self.task.cancel()
            await self._finish()
            return await self.show(interaction)
        if action == "category" and value in self.groups():
            self.category = value
        elif action == "length" and value in map(str, LENGTHS):
            self.length = int(value)
        elif action in ("start", "again"):
            if action == "again":
                self.owner = interaction.user
            return await self._start(interaction)
        return await self.show(interaction)

    # ------------------------------------------------------------------- playing

    async def _start(self, interaction):
        await self.service.may_start(self.owner, self.game, self)
        self.questions = self.draw()
        self.players, self.rewards, self.at = {}, {}, 0
        # Discord lets the bot change the message for 15 minutes, so long quizzes have to be a bit faster.
        self.seconds = min((await self.service.config()).trivia_seconds, LONGEST // len(self.questions) - PAUSE)
        self.service.note_start(self.owner)
        self._ask()
        try:
            await self.show(interaction)
        except BaseException:
            self.phase = SETUP
            raise
        self.start_task(self._run())

    def _ask(self):
        self.phase, self.asked = ASKING, time.monotonic()
        self.until, self.ends = self.asked + self.seconds, int(time.time()) + self.seconds
        self._hurry.clear()
        for player in self.players.values():
            player.answer, player.gained = None, 0

    async def _run(self):
        while True:
            while (left := self.until - time.monotonic()) > 0:
                try:
                    await asyncio.wait_for(self._hurry.wait(), left)
                    self._hurry.clear()
                except TimeoutError:
                    pass
            async with self.lock:
                self._count()
                self.phase = SHOWING
                await self.update()
            await asyncio.sleep(PAUSE)
            async with self.lock:
                self.touched = time.monotonic()
                self.at += 1
                if self.at >= len(self.questions):
                    await self._finish()
                    await self.update()
                    return
                self._ask()
                await self.update()

    async def _answer(self, interaction, choice: int):
        question, now = self.questions[self.at], time.monotonic()
        if choice >= len(question.choices):
            raise GameError("There is no such answer.")
        if now > self.until:
            raise GameError("The time for this question is over.")
        player = self.players.get(interaction.user.id)
        if player is None:
            if len(self.players) >= MAX_PLAYERS:
                raise GameError(f"Up to {MAX_PLAYERS} members can play along.")
            player = self.players[interaction.user.id] = Player(interaction.user)
        if player.answer is not None:
            raise GameError(f"You have answered already: {LETTERS[player.answer]}.")
        player.answer = choice
        if choice == question.right:
            player.gained = 100 + max(0, round(50 * (1 - (now - self.asked) / self.seconds)))
        # No need to wait for the full time once everybody who plays along has answered.
        waiting = any(other.answer is None for other in self.players.values())
        self.until = min(self.until, now + (AFTER_ANSWER if waiting or self.at == 0 else 1.5))
        self.ends = min(self.ends, int(time.time() + self.until - now))
        self._hurry.set()
        await reply(interaction, f"You answered **{LETTERS[choice]}**: {money.plain(question.choices[choice])}")

    def _count(self):
        for player in self.players.values():
            if player.gained:
                player.points += player.gained
                player.right += 1

    async def _finish(self):
        self.phase = OVER
        config, ranking = await self.service.config(), self._ranking()
        several = len(ranking) > 1
        for place, player in enumerate(ranking):
            won = several and place == 0 and player.points > 0 and player.points > ranking[1].points
            result = "won" if won else "push" if player.right or not several else "lost"
            detail = f"{player.right} of {len(self.questions)} right, {player.points} points"
            member = player.member
            await self.store.add(member.id, self.game, result, detail)
            await self.store.count(member.id, self.game, won=won, points=player.points)
            if config.trivia_coins and player.right:
                paid = await self.bank.reward(member, self.game, player.right * config.trivia_coins, config.trivia_day)
                if paid:
                    self.rewards[member.id] = paid

    def _ranking(self) -> list[Player]:
        return sorted(self.players.values(), key=lambda player: -player.points)

    async def expire(self):
        if not self.busy:
            await self.close()

    # ------------------------------------------------------------------ the message

    async def screen(self):
        screens = {SETUP: self._setup, ASKING: self._question, SHOWING: self._question, OVER: self._result}
        return await screens[self.phase]()

    async def _setup(self):
        groups, config, about = self.groups(), await self.service.config(), self.about
        if self.category not in groups:
            self.category = "all"
        if config.trivia_coins:
            about += f"\nEach right answer also brings {(await self.service.currency()).text(config.trivia_coins)}."
        menus = [
            Menu("category", "Which ones?", tuple(
                (key, name, f"{count} {self.plural}") for key, (name, count) in groups.items()), self.category),
            Menu("length", "How many?", tuple((str(count), f"{count} {self.plural}", "") for count in LENGTHS),
                 str(self.length)),
        ]
        picture = await asyncio.to_thread(canvas.file, f"covers/{self.game}")
        start = Button("start", "Start", GREEN, "▶️", off=not groups["all"][1])
        return Screen(self.game, about, picture, [*menus, [start]], alt=f"{GAMES[self.game].name}: choose how to play")

    async def _question(self):
        question, showing = self.questions[self.at], self.phase == SHOWING
        head = f"-# Question {self.at + 1} of {len(self.questions)} · {self.topic(question)}"
        lines = [head, f"## {money.plain(question.text)}"]
        for index, choice in enumerate(question.choices):
            sign = ""
            if showing:
                given = sum(player.answer == index for player in self.players.values())
                sign = (" ✅" if index == question.right else "") + (f" · {given}" if given else "")
            bold = "**" if showing and index == question.right else ""
            lines.append(f"{LETTERS[index]}) {bold}{money.plain(choice)}{bold}{sign}")
        if showing:
            right = [player for player in self._ranking() if player.gained]
            right.sort(key=lambda player: -player.gained)
            names = ", ".join(f"{money.plain(player.member.display_name)} +{player.gained}" for player in right[:10])
            more = f" and {len(right) - 10} more" if len(right) > 10 else ""
            lines.append(f"\n🎯 {names}{more}" if right else "\nNobody knew it.")
        else:
            lines.append(f"\n⏳ The time is over <t:{self.ends}:R>.")
        buttons = [Button(f"a{index}", LETTERS[index], GREEN if showing and index == question.right else GREY,
                          off=showing)
                   for index in range(len(question.choices))]
        rows = [buttons, [Button("stop", "End the quiz", RED)]]
        return Screen(self.game, "\n".join(lines), await self.picture(question), rows, alt=self.topic(question))

    async def _result(self):
        currency, lines = await self.service.currency(), []
        for place, player in enumerate(self._ranking()[:10]):
            sign = ("🥇", "🥈", "🥉")[place] if place < 3 else f"**#{place + 1}**"
            name = money.plain(player.member.display_name)
            line = f"{sign} {name} · **{player.points:,}** points · {player.right} right"
            if player.member.id in self.rewards:
                line += f" · +{currency.text(self.rewards[player.member.id])}"
            lines.append(line)
        picture = await asyncio.to_thread(canvas.file, f"covers/{self.game}")
        return Screen(self.game, "**The quiz is over!**\n" + ("\n".join(lines) or "Nobody answered."), picture,
                      [[Button("again", "Play again", GREEN, "🔁")]], alt="The results of the quiz")
