"""Guess the Flag in Discord, which works like Trivia with pictures."""

import asyncio

from .. import scenes
from ..rules import flags
from .trivia import TriviaQuiz


class FlagQuiz(TriviaQuiz):
    game = "flags"
    about = "Which country has this flag? Everybody in the channel can answer, once per flag. Right answers give 100 " \
            "points, and up to 50 more for being fast."
    plural = "flags"

    def __init__(self, service, key, owner):
        super().__init__(service, key, owner)
        self.category = flags.KNOWN

    def groups(self):
        return {key: (name, len(flags.group(key))) for key, name in flags.GROUPS.items()}

    def draw(self):
        return self.service.flags(self.category, self.length)

    def topic(self, question):
        return flags.GROUPS[self.category]

    async def picture(self, question):
        return await asyncio.to_thread(scenes.flag, question.category)
