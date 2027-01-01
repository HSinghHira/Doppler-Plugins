"""What Auto Setup makes for Server Guard."""

from .auto_setup import ROLE, STAFF, TEXT, WRITE, Piece, Recipe
from .service import MEASURES


class GuardSetup(Recipe):
    pieces = (
        Piece("log", TEXT, "Channel for alerts", "guard-alerts", "log_channel_id", STAFF,
              topic="Hacked accounts and unusual staff activity.",
              intro=("🚨 Server Guard", "Accounts that were caught or stopped appear here, with a button to release "
                                        "them.")),
        Piece("staff", ROLE, "Role to notify", "Staff", "alert_role_id", notified=True),
        Piece("trap", TEXT, "Trap channel", "do-not-write-here", "trap_channel_id", WRITE, optional=True,
              topic="A trap for hacked accounts. Do not write here."),
    )

    async def _posted(self, channel_id: int) -> bool:
        return (await self.service.notice())[0] == channel_id and await self.service.notice_posted()

    async def steps(self, using, names):
        if not using["trap"] or await self._posted(using["trap"]):
            return []
        config = await self.service.config()
        length = f" for {config['trap_days']} days" if config["trap_action"] == "timeout" else ""
        return [f"Post a warning in {names['trap']}. From then on, whoever writes there is "
                f"{MEASURES[config['trap_action']]}{length}."]

    async def message(self):
        return await self.service.notice() if await self.settings.get("trap_channel_id") else (0, 0)

    async def finish(self, guild, using, done):
        if using["trap"] and not await self._posted(using["trap"]):
            await self.service.place_notice()
            done["notice"] = (await self.service.notice())[1]
        return []

    async def undo(self, guild, done):
        if done.get("notice") and (await self.service.notice())[1] == done["notice"]:
            await self.service.remove_notice()

    async def problems(self, guild):
        return await self.service.problems()
