"""What Auto Setup makes for Verifier. Hiding the other channels is up to server_setup.py."""

from .auto_setup import ROLE, STAFF, TEXT, Piece, Recipe, delete_message, is_posted


class VerifierSetup(Recipe):
    place = False
    pieces = (
        Piece("role", ROLE, "Verified role", "Verified", "verified_role_id", given=True),
        # Whoever is not verified has to see it, even where @everyone sees no other channel.
        Piece("channel", TEXT, "Channel to verify in", "verify", locked=True,
              topic="Press the button to see the rest of the server.",
              rights={"members": {"view": 1, "history": 1, "react": -1}}),
        Piece("staff", ROLE, "Staff role that decides", "Staff", "reviewer_role_id", notified=True),
        Piece("review", TEXT, "Channel for members to check", "verification", "review_channel_id", STAFF,
              topic="Members who were held, for staff only.",
              intro=("✅ Verification", "Members who were held appear here. Approve or reject them with the buttons.")),
    )

    async def _panel(self) -> tuple[int, int]:
        panel = await self.service.panel()
        return panel["channel_id"] or 0, panel["message_id"] or 0

    async def current(self, piece):
        return (await self._panel())[0] if piece.key == "channel" else 0

    async def message(self):
        return await self._panel()

    async def _posted(self, channel_id: int) -> bool:
        channel, message = await self._panel()
        return channel == channel_id and await is_posted(self.service.guild, channel, message)

    async def steps(self, using, names):
        if await self._posted(using["channel"]):
            return []
        return [f"Post the panel with the button to verify in {names['channel']}."]

    async def finish(self, guild, using, done):
        if not await self._posted(using["channel"]):
            posted = await self.service.publish(guild.get_channel(using["channel"]))
            done["panel"] = [using["channel"], posted["message_id"]]
        if await self.service.setup.undo_plan() is not None:
            return []
        return ["Other channels are still open to everybody. To give existing members the role and hide the channels, "
                "close this and press Show what would change."]

    async def undo(self, guild, done):
        if done.get("panel"):
            await delete_message(guild, *done["panel"])
            if (await self._panel())[1] == done["panel"][1]:
                await self.service.store.clear_published()

    async def problems(self, guild):
        return [problem["text"] for problem in await self.service.problems()]
