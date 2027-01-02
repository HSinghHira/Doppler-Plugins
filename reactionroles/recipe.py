"""What Auto Setup makes for Reaction Roles."""

from dataclasses import replace

from .auto_setup import ROLE, TEXT, WAIT, Piece, Recipe, is_posted
from .panel import Entry, Panel

TITLE = "Choose your roles"
TEXT_ABOVE = "Press a button to get a role, and again to give it back. You are only notified about what you choose."
OFFERED = (
    ("news", "Announcements", "📢"), ("events", "Events", "📅"), ("giveaways", "Giveaways", "🎁"),
    ("games", "Free Games", "🎮"),
)


class RolesSetup(Recipe):
    pieces = (
        Piece("channel", TEXT, "Channel", "roles", topic="Choose your roles here.", locked=True),
        *(Piece(key, ROLE, f"{emoji} Role", name, optional=True, given=True) for key, name, emoji in OFFERED),
        Piece("wait", WAIT, "Members need this role first", setting="required_role_id",
              gate=("who", "role"), must=True),
    )

    async def _panel(self) -> Panel | None:
        return next((panel for panel in await self.service.store.all() if panel.title == TITLE), None)

    async def current(self, piece):
        panel = await self._panel()
        if panel is None or piece.kind == WAIT:
            return 0
        if piece.key == "channel":
            return panel.channel_id
        emoji = next(emoji for key, _, emoji in OFFERED if key == piece.key)
        return next((entry.role_id for entry in panel.entries if entry.emoji == emoji), 0)

    @staticmethod
    def _wanted(using) -> tuple[Entry, ...]:
        return tuple(Entry(using[key], emoji=emoji) for key, _, emoji in OFFERED if using[key])

    async def _done(self, using) -> bool:
        """Whether the message is there already, or there is nothing to put on it."""
        entries, panel = self._wanted(using), await self._panel()
        if not entries:
            return True
        have = {entry.role_id for entry in panel.entries} if panel else set()
        return panel is not None and panel.channel_id == using["channel"] \
            and {entry.role_id for entry in entries} <= have \
            and await is_posted(self.service.guild, panel.channel_id, panel.message_id)

    async def message(self):
        panel = await self._panel()
        return (panel.channel_id, panel.message_id) if panel else (0, 0)

    async def steps(self, using, names):
        return [] if await self._done(using) else [f"Post a message with a button for each role in {names['channel']}."]

    async def finish(self, guild, using, done):
        if await self._done(using):
            return []
        panel = await self._panel()
        wanted = replace(panel or Panel(TITLE, TEXT_ABOVE), entries=self._wanted(using))
        panel_id, warnings = await self.service.save_panel(panel.id if panel else 0, wanted, using["channel"])
        if panel is None:
            done["panel"] = panel_id
        return [warnings] if warnings else []

    async def undo(self, guild, done):
        if done.get("panel"):
            await self.service.delete_panel(done["panel"])

    async def problems(self, guild):
        hold_up, panels = await self.service.page()
        return [*([hold_up] if hold_up else []), *(problem for _, found in panels for problem in found)]
