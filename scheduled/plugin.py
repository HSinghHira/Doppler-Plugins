"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .cog import ScheduleCog
from .endpoints import register
from .service import ScheduleService


class ScheduledPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "timezone", SettingType.STRING, default="UTC", label="Time zone",
            description="Such as Europe/Berlin or America/New_York. All times of this plugin are in this time zone, "
                        "so changing it moves every message.",
        ),
        PluginSetting(
            "late_hours", SettingType.INT, default=6, min=0, max=72, label="Post late for up to (hours)",
            description="If the bot was offline or could not post at the right time, it still posts within this many "
                        "hours, and skips the message after that. With 0 it waits no longer than 10 minutes.",
        ),
    )

    async def setup(self):
        try:
            self.service = ScheduleService(self)
            await self.service.start()
            await self.ctx.add_cog(ScheduleCog(self.service))
            register(self, self.service)
            self.service.begin()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.service.stop()
