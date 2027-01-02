"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import AutoReactCog
from .endpoints import register
from .recipe import ReactSetup
from .service import ReactService


class AutoReactPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "active", SettingType.BOOL, default=True, label="React to new messages",
            description="Turn this off to stop all rules at once. Reactions that are to go away still do.",
        ),
        PluginSetting(
            "several", SettingType.SELECT, default="all", label="When several rules fit a message",
            choices=(("all", "Add the reactions of all of them"), ("first", "Only follow the first one in the list")),
            description="Discord allows 20 different reactions on one message.",
        ),
        PluginSetting(
            "ignored_role_id", SettingType.ROLE, default=0, label="Role that never gets reactions",
            description="For members who do not want them.",
        ),
        # Here rather than in the database, so that Server Backup can point them at restored channels and roles.
        PluginSetting("rules", SettingType.TEXT, default="", label="Rules", hidden=True),
        PluginSetting("paused", SettingType.TEXT, default="", label="Paused channels", hidden=True),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = ReactService(self)
            await self.service.start()
            await self.ctx.add_cog(AutoReactCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, ReactSetup(self))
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
