"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import RemindersCog
from .endpoints import register
from .recipe import Reminders
from .service import ReminderService


class RemindersPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "timezone", SettingType.STRING, default="UTC", label="Time zone",
            description="Such as Europe/Berlin or America/New_York. It counts for members who did not choose their "
                        "own with /reminders timezone. Reminders that exist already keep their time.",
        ),
        PluginSetting(
            "channel_id", SettingType.CHANNEL, default=0, label="Channel for members without direct messages",
            description="Optional. If a member does not accept direct messages, the bot mentions them here, and only "
                        "they can open the reminder. Without a channel, they do not get it.",
        ),
        PluginSetting(
            "public", SettingType.BOOL, default=True, label="Allow reminders in channels",
            description="Members can then be reminded in a channel in which they may write, where others see it too. "
                        "The filters of the Moderation plugin apply.",
        ),
        PluginSetting("repeats", SettingType.BOOL, default=True, label="Allow reminders that repeat",
                      description="Once a day at the most. Turning it off keeps those that exist."),
        PluginSetting("most", SettingType.INT, default=25, min=1, max=100, label="Reminders for each member",
                      description="How many a member can have waiting at the same time."),
        MEMORY,
    )

    async def setup(self):
        cog = None
        try:
            self.service = ReminderService(self)
            await self.service.start()
            cog = RemindersCog(self.service)
            await self.ctx.add_cog(cog)
            register(self, self.service)
            self.auto_setup = AutoSetup(self, Reminders(self))
            self.auto_setup.add_endpoints()
            self.service.begin()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            if cog is not None:
                cog.withdraw()
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        # Let running actions finish before Doppler closes the database.
        await self.service.stop()
