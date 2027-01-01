"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .cog import BuilderCog
from .endpoints import register
from .service import BuilderService


class EmbedBuilderPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "who", SettingType.SELECT, default="everyone", label="Who gets roles from buttons",
            choices=(
                ("everyone", "Everyone on the server"),
                ("role", "Only members with the role below, for example after verification"),
                ("always", "Everyone on the server, also before verification"),
            ),
            description="With the Verifier plugin installed, \"Everyone on the server\" gives nobody a role, so that "
                        "nobody gets in unverified. Choose one of the other two. Buttons that only answer always work.",
        ),
        PluginSetting(
            "required_role_id", SettingType.ROLE, default=0, label="Role they need",
            description="Used with the second choice above. For Verifier, choose its verified role. No button ever "
                        "hands this role out, whichever choice you make.",
        ),
        PluginSetting(
            "live_minutes", SettingType.INT, default=15, min=10, max=1440, label="Update live messages every (minutes)",
            description="How often the numbers in live messages are brought up to date. A message is only changed when "
                        "a number is different.",
        ),
    )

    async def setup(self):
        try:
            self.service = BuilderService(self)
            await self.service.start()
            await self.ctx.add_cog(BuilderCog(self.service))
            register(self, self.service)
            self.service.begin()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.service.stop()
