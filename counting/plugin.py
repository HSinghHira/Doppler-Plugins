"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import CountingCog
from .endpoints import register
from .recipe import Counting
from .service import CountingService


class CountingPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "channel_id", SettingType.CHANNEL, default=0, label="Counting channel",
            description="A normal text channel. Moving the game to another channel keeps the count.",
        ),
        PluginSetting(
            "mistake", SettingType.SELECT, default="reset", label="After a wrong number",
            choices=(
                ("reset", "Start again from 1"),
                ("hundred", "Go back to the last full hundred"),
                ("ten", "Go back to the last full ten"),
                ("keep", "Carry on, nothing is lost"),
            ),
        ),
        PluginSetting(
            "chances", SettingType.INT, default=0, min=0, max=10, label="Second chances",
            description="How many wrong numbers are forgiven before the count is lost. Then they start anew.",
        ),
        PluginSetting(
            "turns", SettingType.SELECT, default="ignore", label="Two numbers in a row by the same member",
            choices=(
                ("ignore", "Do not count, somebody else has to go on"),
                ("mistake", "Are a mistake, like a wrong number"),
                ("allow", "Are allowed"),
            ),
        ),
        PluginSetting(
            "pause", SettingType.INT, default=0, min=0, max=10080, label="Pause after a mistake, in minutes",
            description="During this time, numbers by whoever made the mistake do not count. 0 turns it off.",
        ),
        PluginSetting(
            "sums", SettingType.BOOL, default=True, label="Accept sums",
            description="Members can write 6*7 or (5+3)^2 instead of the number. A wrong sum costs nothing.",
        ),
        PluginSetting(
            "milestone", SettingType.INT, default=100, min=0, max=1_000_000, label="Celebrate every",
            description="Posts a message whenever the count reaches a multiple of this. 0 turns it off.",
        ),
        PluginSetting(
            "reactions", SettingType.BOOL, default=True, label="React to numbers",
            description="✅ for a correct number, 🏆 above the record, 💯 for full hundreds and ❌ for a mistake.",
        ),
        PluginSetting(
            "guard", SettingType.BOOL, default=True, label="Say when the last number is deleted or edited",
            description="So that nobody can trick others into a mistake.",
        ),
        PluginSetting(
            "tidy", SettingType.BOOL, default=False, label="Delete everything else in the channel",
            description="Chat and numbers that do not count are deleted. Mistakes stay, and so does anything "
                        "written by bots and by members with Manage Messages.",
        ),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = CountingService(self)
            await self.service.start()
            await self.ctx.add_cog(CountingCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, Counting(self))
            self.auto_setup.add_endpoints()
            self.service.begin()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        # Let running actions finish before Doppler closes the database.
        await self.service.stop()
