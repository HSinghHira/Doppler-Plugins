"""Entrypoint: settings and registration."""

import asyncio

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import AutoRoleCog
from .recipe import AutoRoleSetup
from .service import AutoRoleService


class AutoRolePlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "role_1_id", SettingType.ROLE, default=0, label="Role for new members",
            description="The bot's own role must be above it. Roles with staff permissions are never given.",
        ),
        PluginSetting("role_2_id", SettingType.ROLE, default=0, label="Second role", description="Optional."),
        PluginSetting("role_3_id", SettingType.ROLE, default=0, label="Third role", description="Optional."),
        PluginSetting(
            "give_when", SettingType.SELECT, default="join", label="Give roles",
            choices=(
                ("join", "When they join"),
                ("role", "Once they have the role below, for example after verification"),
                ("always", "When they join, without waiting for verification"),
            ),
            description="With the Verifier plugin installed, \"When they join\" gives nothing, so that nobody gets "
                        "in unverified. Choose one of the other two. Members who still have to accept the server's "
                        "rules in Discord always do that first.",
        ),
        PluginSetting(
            "wait_role_id", SettingType.ROLE, default=0, label="Role to wait for",
            description="Only used with the second choice above. For Verifier, choose its verified role.",
        ),
        PluginSetting(
            "bot_role_id", SettingType.ROLE, default=0, label="Role for new bots",
            description="Optional. Bots get only this one, as soon as they are added.",
        ),
        MEMORY,
    )

    _background: asyncio.Task | None = None

    async def setup(self):
        try:
            self.service = AutoRoleService(self)
            self.auto_setup = AutoSetup(self, AutoRoleSetup(self))
            await self.service.start()
            await self.ctx.add_cog(AutoRoleCog(self.service, self.auto_setup))
            self._background = asyncio.create_task(self.service.run(), name="autorole-background")
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        # Let running actions finish before Doppler closes the database.
        await self.service.stop()
        if self._background is not None:
            self._background.cancel()
            await asyncio.gather(self._background, return_exceptions=True)
