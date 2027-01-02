"""What Auto Setup makes for Temp Voice Channels."""

from dataclasses import replace

from .auto_setup import CATEGORY, TEXT, VOICE, WRITE, Piece, Recipe, is_posted


class VoiceSetup(Recipe):
    place = False
    pieces = (
        Piece("category", CATEGORY, "Category", "Voice channels", optional=True),
        Piece("hub", VOICE, "Channel to join for a channel of your own", "➕ Create a channel", access=WRITE,
              inside="category"),
        Piece("controls", TEXT, "Channel with the control buttons", "voice-controls", inside="category", optional=True,
              topic="Control your voice channel with the buttons below.", locked=True),
    )

    async def wanted(self):
        # Creator channels that exist already stay where they are.
        return tuple(replace(piece, wanted=not self.service.hubs) if piece.key == "category" else piece
                     for piece in self.pieces)

    async def current(self, piece):
        guild = self.service.guild
        hub = next((channel for hub_id in self.service.hubs if (channel := guild.get_channel(hub_id))), None)
        if piece.key == "controls":
            return (await self.service.controls())[0]
        if hub is None:
            return 0
        return hub.id if piece.key == "hub" else hub.category_id or 0

    async def _posted(self, channel_id: int) -> bool:
        channel, message = await self.message()
        return channel == channel_id and await is_posted(self.service.guild, channel, message)

    async def message(self):
        return await self.service.controls()

    async def steps(self, using, names):
        found = []
        if using["hub"] not in self.service.hubs:
            found.append(f"Give everybody who joins {names['hub']} a voice channel of their own.")
        if using["controls"] and not await self._posted(using["controls"]):
            found.append(f"Post a message with the control buttons in {names['controls']}.")
        return found

    async def finish(self, guild, using, done):
        if using["hub"] not in self.service.hubs:
            await self.service.save_hub(using["hub"])
            done["hub"] = using["hub"]
        if using["controls"] and not await self._posted(using["controls"]):
            await self.service.post_controls(using["controls"])
            done["controls"] = True
        return []

    async def undo(self, guild, done):
        if done.get("controls"):
            await self.service.remove_controls()
        if done.get("hub") in self.service.hubs:
            await self.service.remove_hub(done["hub"])

    async def problems(self, guild):
        config, found = await self.service.config(), self.service.notes()
        for hub in self.service.hubs.values():
            found += self.service.hub_problems(guild, hub, config)
        return found
