"""What Auto Setup makes for Rules Writer."""

from .auto_setup import TEXT, Piece, Recipe, delete_message, is_posted
from .library import examples
from .rules import RuleSet


class RulesSetup(Recipe):
    pieces = (Piece("channel", TEXT, "Channel for the rules", "rules", topic="Please read these first.",
                    locked=True),)

    async def _first(self) -> RuleSet | None:
        """The rules that are posted, or else the first that could be."""
        sets = [rules for rules in await self.service.all() if rules.rules]
        return next((rules for rules in sets if rules.message_id), sets[0] if sets else None)

    async def current(self, piece):
        rules = await self._first()
        return rules.channel_id if rules and rules.message_id else 0

    async def _posted(self, using) -> bool:
        channel, message = await self.message()
        return channel == using["channel"] and await is_posted(self.service.require_guild(), channel, message)

    async def message(self):
        rules = await self._first()
        return (rules.channel_id, rules.message_id) if rules else (0, 0)

    async def steps(self, using, names):
        if await self._posted(using):
            return []
        rules = await self._first()
        what = f"your rules \"{rules.title}\"" if rules else "nine ready-made rules, which you can change afterwards,"
        return [f"Post {what} in {names['channel']}."]

    async def finish(self, guild, using, done):
        if await self._posted(using):
            return []
        before = await self._first()
        rules, warning = await self.service.save(before or examples()["community"][1], using["channel"])
        if before is None:
            done["rules"] = rules.id
        elif not before.message_id:
            done["message"] = [rules.channel_id, rules.message_id]
        return [warning] if warning else []

    async def undo(self, guild, done):
        if any(rules.id == done.get("rules") for rules in await self.service.all()):
            await self.service.delete(done["rules"])
        if done.get("message"):
            await delete_message(guild, *done["message"])
