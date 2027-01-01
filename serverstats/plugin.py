"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .cog import StatsCog
from .endpoints import register
from .names import DIGITS, FORMATS
from .service import StatsService


class ServerStatsPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "interval", SettingType.INT, default=10, min=5, max=1440, label="Minutes between updates",
            description="Discord allows two new names for a channel in 10 minutes, so less than 5 is not possible.",
        ),
        PluginSetting(
            "number_format", SettingType.SELECT, default="comma", label="Numbers",
            choices=tuple(FORMATS.items()), description="How large numbers are written.",
        ),
        PluginSetting(
            "digits", SettingType.SELECT, default="normal", label="Digits",
            choices=tuple((style, f"{name}: {digits}") for style, (name, digits) in DIGITS.items()),
            description="Fancy digits are symbols, which screen readers may not read out.",
        ),
        PluginSetting("category_id", SettingType.INT, default=0, label="Category of the counters", hidden=True),
    )

    async def setup(self):
        try:
            self.service = StatsService(self)
            await self.service.start()
            await self.ctx.add_cog(StatsCog(self.service))
            register(self, self.service)
            self.service.begin()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.service.stop()
