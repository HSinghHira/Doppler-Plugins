"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import ReactionRolesCog
from .endpoints import register_endpoints
from .recipe import RolesSetup
from .service import ReactionRolesService


class ReactionRolesPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "who", SettingType.SELECT, default="everyone", label="Who can choose roles",
            choices=(
                ("everyone", "Everyone on the server"),
                ("role", "Only members with the role below, for example after verification"),
                ("always", "Everyone on the server, also before verification"),
            ),
            description="With the Verifier plugin installed, \"Everyone on the server\" lets nobody choose, so that "
                        "nobody gets in unverified. Choose one of the other two.",
        ),
        PluginSetting(
            "required_role_id", SettingType.ROLE, default=0, label="Role they need",
            description="Used with the second choice above. For Verifier, choose its verified role. Panels never "
                        "hand this role out, whichever choice you make.",
        ),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = ReactionRolesService(self)
            await self.service.start()
            await self.ctx.add_cog(ReactionRolesCog(self.service))
            register_endpoints(self, self.service)
            self.auto_setup = AutoSetup(self, RolesSetup(self))
            self.auto_setup.add_endpoints()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        # Let running actions finish before Doppler closes the database.
        await self.service.stop()
