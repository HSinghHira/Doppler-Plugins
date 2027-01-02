"""What Auto Setup makes for Question of the Day."""

from dataclasses import replace

import discord

from .auto_setup import POSTING, READ, ROLE, STAFF, TEXT, WAIT, WRITE, Piece, Recipe
from .library import SIZE

CHANNEL = Piece(
    "channel", TEXT, "Channel for questions", "question-of-the-day", "channel_id", READ,
    topic="A new question for everybody.", uses=("threads",),
    needs=(*POSTING, "create_public_threads", "send_messages_in_threads", "read_message_history"),
    intro=("❓ Question of the Day", "A new question is asked here regularly. Answer each one to build a streak, which "
           "`/qotd streak` shows. With `/qotd suggest`, you can send a question of your own."))


class QotdSetup(Recipe):
    pieces = (
        CHANNEL,
        Piece("staff", ROLE, "Staff role", "Staff", "staff_role_id"),
        Piece("staff_channel", TEXT, "Channel for staff", "question-review", "staff_channel_id", STAFF,
              topic="Questions by members, for staff only.",
              intro=("❓ Questions by members", "Members can suggest questions. Staff approve, change or deny them "
                     "here. The bot also says here when it runs out of questions.")),
        Piece("ping", ROLE, "Role to notify", "Question of the Day", "ping_role_id", optional=True, wanted=False,
              notified=True),
        Piece("reward", ROLE, "Role for the first milestone", "Regular", "role_1_id", optional=True, wanted=False,
              given=True),
        Piece("wait", WAIT, "Who can suggest questions", setting="suggest_role_id"),
    )

    async def wanted(self):
        guild = self.service.guild
        if guild and isinstance(guild.get_channel(await self.settings.get("channel_id")), discord.ForumChannel):
            return self.pieces[1:]      # Auto Setup knows no forums, and must not replace one.
        if await self.settings.get("answers_in") == "channel":
            return (replace(CHANNEL, access=WRITE, uses=()), *self.pieces[1:])
        return self.pieces

    async def steps(self, using, names):
        if (await self.service.store.counts())["all"]:
            return []
        return [f"Add the {SIZE} ready-made questions, which you can change or delete."]

    async def finish(self, guild, using, done):
        if not (await self.service.store.counts())["all"]:
            done["library"] = True
            await self.service.add_library(None)
        return []

    async def undo(self, guild, done):
        if done.get("library"):
            await self.service.store.clear(origin="library")

    async def problems(self, guild):
        return await self.service.notices()
