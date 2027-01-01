"""Entrypoint: registration. There are no settings; everything belongs to a set of rules."""

from dopplerbot.plugins.api import Plugin

from .cog import RulesWriterCog
from .endpoints import register_endpoints
from .service import RulesWriterService


class RulesWriterPlugin(Plugin):
    async def setup(self):
        try:
            self.service = RulesWriterService(self)
            await self.service.start()
            await self.ctx.add_cog(RulesWriterCog(self.service))
            register_endpoints(self, self.service)
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        # Let running actions finish before Doppler closes the database.
        await self.service.stop()
