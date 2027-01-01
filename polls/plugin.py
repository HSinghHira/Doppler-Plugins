"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import PollCog
from .endpoints import register
from .recipe import PollsSetup
from .service import PollService


class PollsPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "who", SettingType.SELECT, default="everyone", label="Who can vote",
            choices=(
                ("everyone", "Everyone on the server"),
                ("role", "Only members with the role below, for example after verification"),
                ("always", "Everyone on the server, also before verification"),
            ),
            description="This is for all polls. Each one can ask for a role as well. While the Verifier plugin is "
                        "installed, nobody can vote with the first choice, so that nobody gets in unverified by "
                        "accident.",
        ),
        PluginSetting(
            "need_role_id", SettingType.ROLE, default=0, label="Role they need",
            description="Only used with the second choice above. For Verifier, choose its verified role.",
        ),
        PluginSetting(
            "timezone", SettingType.STRING, default="UTC", label="Time zone",
            description="Such as Europe/Berlin or America/New_York. Used for the times you write in /poll create, and "
                        "so that polls that repeat keep their time when the clocks change. In Discord, everybody sees "
                        "times in their own time zone.",
        ),
        PluginSetting(
            "keep_days", SettingType.INT, default=90, min=1, max=365, label="Keep past polls for (days)",
            description="After that, the poll and its votes are deleted here. The messages in Discord stay.",
        ),
        PluginSetting(
            "default_channel_id", SettingType.CHANNEL, default=0, label="Usual channel",
            description="Chosen for you when you add a poll on the page.",
        ),
        PluginSetting(
            "default_role_id", SettingType.ROLE, default=0, label="Usual role to notify",
            description="Chosen for you when you add a poll on the page.",
        ),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = PollService(self)
            await self.service.start()
            await self.ctx.add_cog(PollCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, PollsSetup(self))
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
