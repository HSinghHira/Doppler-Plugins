"""What Auto Setup makes for Reminders."""

from .auto_setup import TEXT, WRITE, Piece, Recipe


class Reminders(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel for members without direct messages", "reminders", "channel_id", WRITE,
              optional=True, topic="Ask the bot to remind you of something with /remind",
              uses=("commands",),
              intro=("🔔 Reminders", "Use `/remind` in any channel, such as `/remind when: tomorrow 9:00 what: Call "
                     "the dentist`. The bot sends you a direct message at that time. If you do not accept direct "
                     "messages from this server, it mentions you here, and only you can open the reminder.\n\n"
                     "`/reminders list` shows yours, and `/reminders timezone` sets where you live.")),
    )

    async def problems(self, guild):
        return await self.service.problems(guild)
