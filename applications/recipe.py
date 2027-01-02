"""What Auto Setup makes for Staff Applications."""

from .auto_setup import ROLE, STAFF, TEXT, WAIT, Piece, Recipe, is_posted


class Applications(Recipe):
    pieces = (
        Piece("panel", TEXT, "Channel to apply in", "apply", topic="Apply for the team with the buttons below.",
              locked=True),
        Piece("review", TEXT, "Channel for new applications", "staff-applications", "review_channel_id", STAFF,
              topic="New applications, for staff only."),
        Piece("staff", ROLE, "Role that decides", "Staff", "staff_role_id", notified=True),
        Piece("team", ROLE, "Role for accepted members", "Trial Moderator", optional=True, given=True),
        Piece("wait", WAIT, "Who can apply", setting="needed_role_id"),
    )

    async def current(self, piece):
        return (await self.service.panel())["channel_id"] if piece.key == "panel" else 0

    def _first(self) -> int | None:
        """The position to open: none when somebody has opened one already."""
        positions = self.service.positions
        if any(position["open"] for position in positions.values()):
            return None
        return next((number for number, position in positions.items() if not position["roles"]), None)

    async def wanted(self):
        return tuple(piece for piece in self.pieces if piece.key != "team" or self._first() is not None)

    async def steps(self, using, names):
        found, number = [], self._first()
        if number is not None and names["team"]:
            name = self.service.positions[number]["name"]
            found.append(f"Open the position {name}, which gives {names['team']}.")
        if not await self._posted(using["panel"]):
            found.append(f"Post the panel with the buttons to apply in {names['panel']}.")
        return found

    async def message(self):
        panel = await self.service.panel()
        return panel["channel_id"], panel["message_id"]

    async def _posted(self, channel_id: int) -> bool:
        """Whether the panel is in this channel already."""
        channel, message = await self.message()
        return channel == channel_id and await is_posted(self.service.guild, channel, message)

    async def finish(self, guild, using, done):
        if (number := self._first()) is not None and using.get("team"):
            await self.service.change_position(number, open=True, roles=[using["team"]])
            done["position"], done["team"] = number, using["team"]
        if not await self._posted(using["panel"]):
            await self.service.publish(using["panel"])
            done["panel"] = (await self.service.panel())["message_id"]
        return []

    async def undo(self, guild, done):
        number = done.get("position")
        if number in self.service.positions and self.service.positions[number]["roles"] == [done["team"]]:
            await self.service.change_position(number, open=False, roles=[])
        if done.get("panel") and (await self.service.panel())["message_id"] == done["panel"]:
            await self.service.remove_panel()

    async def problems(self, guild):
        return await self.service.notices()
