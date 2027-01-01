"""Entrypoint: registration. There are no settings to choose; everything belongs to a set of rules."""

from dopplerbot.plugins.api import Plugin

from .auto_setup import MEMORY, AutoSetup
from .cog import RulesWriterCog
from .endpoints import register_endpoints
from .recipe import RulesSetup
from .service import RulesWriterService


class RulesWriterPlugin(Plugin):
    SETTINGS = (MEMORY,)

    async def setup(self):
        try:
            self.service = RulesWriterService(self)
            await self.service.start()
            await self.ctx.add_cog(RulesWriterCog(self.service))
            register_endpoints(self, self.service)
            self.auto_setup = AutoSetup(self, RulesSetup(self))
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
