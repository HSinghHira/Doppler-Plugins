"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import ApplicationsCog
from .endpoints import register
from .recipe import Applications
from .service import ApplicationService


class ApplicationsPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "review_channel_id", SettingType.CHANNEL, default=0, label="Channel for new applications",
            description="A private channel where staff accept or reject them. They can always do so on this page, too.",
        ),
        PluginSetting(
            "staff_role_id", SettingType.ROLE, default=0, label="Role that decides",
            description="May accept and reject applications. People with Manage Server always may.",
        ),
        PluginSetting(
            "ping_staff", SettingType.BOOL, default=True, label="Notify that role about new applications",
        ),
        PluginSetting(
            "needed_role_id", SettingType.ROLE, default=0, label="Who can apply",
            description="Only members with this role. Without one, everybody can. With Verifier, choose its verified "
                        "role.",
        ),
        PluginSetting(
            "wait_days", SettingType.INT, default=30, min=0, max=365, label="Days to wait after a rejection",
            description="Before the same member can apply for the same position again. 0 turns this off.",
        ),
        PluginSetting(
            "tell_member", SettingType.BOOL, default=True, label="Tell members what was decided",
            description="Sends them a direct message. Without it, they can look with /application mine.",
        ),
        PluginSetting(
            "announce_channel_id", SettingType.CHANNEL, default=0, label="Channel that welcomes new staff",
            description="Everybody who is accepted is named here. Leave it empty to announce nothing.",
        ),
        PluginSetting(
            "keep_days", SettingType.INT, default=90, min=0, max=3650, label="Days to keep answers",
            description="Counted from the decision. After that, the answers are deleted here and in the channel, and "
                        "only the decision is kept. 0 keeps them for good.",
        ),
        MEMORY,
    )

    async def setup(self):
        cog = None
        try:
            self.service = ApplicationService(self)
            await self.service.start()
            cog = ApplicationsCog(self.service)
            await self.ctx.add_cog(cog)
            self.service.has_page = register(self, self.service)
            self.auto_setup = AutoSetup(self, Applications(self))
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
