"""Entrypoint: settings and registration."""

import asyncio

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import AlertsCog
from .endpoints import register
from .recipe import AlertsSetup
from .service import AlertService


class SocialAlertsPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "stream_minutes", SettingType.INT, default=2, min=1, max=30, label="Minutes between checks for streams",
            description="How soon you hear that somebody is live on Twitch or Kick.",
        ),
        PluginSetting(
            "post_minutes", SettingType.INT, default=10, min=5, max=120, label="Minutes between checks for posts",
            description="For everything else. Websites may block bots that ask too often, so shorter is not always "
                        "better.",
        ),
        PluginSetting(
            "local_feeds", SettingType.BOOL, default=False, label="Allow feeds from your own network",
            description="Only needed if you run something like RSSHub or FreshRSS at a private address. Leave this "
                        "off otherwise, so that nobody can make the bot read pages inside your network.",
        ),
        PluginSetting(
            "youtube_key", SettingType.SECRET, label="YouTube: API key",
            description="Optional. Makes YouTube alerts more reliable.",
        ),
        PluginSetting("twitch_client_id", SettingType.SECRET, label="Twitch: client ID"),
        PluginSetting("twitch_client_secret", SettingType.SECRET, label="Twitch: client secret"),
        PluginSetting("kick_client_id", SettingType.SECRET, label="Kick: client ID"),
        PluginSetting("kick_client_secret", SettingType.SECRET, label="Kick: client secret"),
        PluginSetting(
            "x_token", SettingType.SECRET, label="X: bearer token",
            description="X charges for every post that is read.",
        ),
        PluginSetting(
            "default_channel_id", SettingType.CHANNEL, default=0, label="Usual channel",
            description="Chosen for you when you add an alert on the page.",
        ),
        PluginSetting(
            "default_role_id", SettingType.ROLE, default=0, label="Usual role to notify",
            description="Chosen for you when you add an alert on the page.",
        ),
        MEMORY,
    )

    _background: asyncio.Task | None = None

    async def setup(self):
        try:
            self.service = AlertService(self)
            await self.service.start()
            await self.ctx.add_cog(AlertsCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, AlertsSetup(self))
            self.auto_setup.add_endpoints()
            self._background = asyncio.create_task(self.service.run(), name="socialalerts-background")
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
