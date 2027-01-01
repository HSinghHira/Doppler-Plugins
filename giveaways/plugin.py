"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import GiveawayCog
from .endpoints import register
from .messages import DEFAULT_MESSAGE
from .recipe import GiveawaysSetup
from .service import GiveawayService


class GiveawaysPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "win_message", SettingType.TEXT, default=DEFAULT_MESSAGE, label="Message to the winners",
            description="Posted below the giveaway when it ends. You can use {winners}, {prize}, {host} and {server}, "
                        "and Discord's formatting. {winners} mentions them.",
        ),
        PluginSetting(
            "dm", SettingType.BOOL, default=False, label="Also send winners a private message",
            description="Members who do not accept private messages still see the message in the channel.",
        ),
        PluginSetting(
            "who", SettingType.SELECT, default="everyone", label="Who can enter",
            choices=(
                ("everyone", "Everyone on the server"),
                ("role", "Only members with the role below, for example after verification"),
                ("always", "Everyone on the server, also before verification"),
            ),
            description="This is for all giveaways. Each one can ask for more. While the Verifier plugin is installed, "
                        "nobody can enter with the first choice, so that nobody wins unverified by accident.",
        ),
        PluginSetting(
            "need_role_id", SettingType.ROLE, default=0, label="Role they need",
            description="Only used with the second choice above. For Verifier, choose its verified role.",
        ),
        PluginSetting(
            "keep_days", SettingType.INT, default=30, min=1, max=365, label="Keep ended giveaways for (days)",
            description="You can draw new winners for this long. After that, the giveaway and the list of who entered "
                        "are deleted here. The messages in Discord stay.",
        ),
        PluginSetting(
            "default_channel_id", SettingType.CHANNEL, default=0, label="Usual channel",
            description="Chosen for you when you add a giveaway on the page.",
        ),
        PluginSetting(
            "default_role_id", SettingType.ROLE, default=0, label="Usual role to notify",
            description="Chosen for you when you add a giveaway on the page.",
        ),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = GiveawayService(self)
            await self.service.start()
            await self.ctx.add_cog(GiveawayCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, GiveawaysSetup(self))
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
