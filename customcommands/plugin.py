"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import CommandsCog
from .endpoints import register
from .recipe import CommandsSetup
from .service import CommandService


class CustomCommandsPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "cooldown", SettingType.INT, default=5, min=0, max=3600, label="Pause between two uses, in seconds",
            description="How long a member waits before using the same one of your own commands again. Staff with "
                        "Manage Messages never wait, and neither does anybody for private answers.",
        ),
        PluginSetting(
            "announce_locks", SettingType.BOOL, default=True, label="Say in the channel when it is locked or unlocked",
        ),
        PluginSetting(
            "log_channel_id", SettingType.CHANNEL, default=0, label="Log channel",
            description="Notes who used /clear, /lock, /unlock, /say and /move-all. Choose a channel that only "
                        "staff can see.",
        ),
        PluginSetting("off", SettingType.STRING, default="[]", hidden=True),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = CommandService(self)
            await self.service.start()
            await self.ctx.add_cog(CommandsCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, CommandsSetup(self))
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
