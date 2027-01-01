"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .cog import BackupCog
from .endpoints import register
from .service import BackupService


class ServerBackupPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "every", SettingType.SELECT, default="24", label="Make a backup",
            choices=(
                ("6", "Every 6 hours"), ("12", "Every 12 hours"), ("24", "Every day"), ("168", "Every week"),
                ("0", "Only when I ask for one"),
            ),
            description="When nothing has changed since the last backup, no new one is saved. That one is marked as "
                        "checked instead.",
        ),
        PluginSetting(
            "keep", SettingType.INT, default=30, min=3, max=200, label="Automatic backups to keep",
            description="Older ones are deleted. Backups that you made or chose to keep stay until you delete them.",
        ),
        PluginSetting(
            "members", SettingType.BOOL, default=True, label="Remember who has which role",
            description="So that a deleted role can be given back to its members. Only their Discord IDs are saved.",
        ),
    )

    async def setup(self):
        try:
            self.service = BackupService(self)
            await self.service.start()
            await self.ctx.add_cog(BackupCog(self.service))
            register(self, self.service)
            self.service.begin()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        # Let running work finish before Doppler closes the database.
        await self.service.stop()
