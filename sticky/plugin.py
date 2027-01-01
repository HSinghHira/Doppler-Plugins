"""Entrypoint: registration. Everything there is to choose belongs to a single sticky message, not to the plugin."""

from dopplerbot.plugins.api import Plugin

from .cog import StickyCog
from .endpoints import register
from .service import StickyService


class StickyPlugin(Plugin):
    async def setup(self):
        try:
            self.service = StickyService(self)
            await self.service.start()
            await self.ctx.add_cog(StickyCog(self.service))
            register(self, self.service)
            self.service.begin()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        # Let running actions finish before Doppler closes the database.
        await self.service.stop()
