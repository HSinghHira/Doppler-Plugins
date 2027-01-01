"""Entrypoint: settings and registration."""

import asyncio

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import WelcomeCog
from .endpoints import register
from .recipe import WelcomeSetup
from .service import WelcomeService

PLACEHOLDERS = "You can use {mention}, {name}, {username}, {server} and {count}, and Discord's formatting."


class WelcomePlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "welcome_channel_id", SettingType.CHANNEL, default=0, label="Welcome channel",
            description="A normal text channel. Without one, no welcome messages are posted.",
        ),
        PluginSetting(
            "welcome_message", SettingType.TEXT, default="Welcome to **{server}**, {mention}!",
            label="Welcome message", description=PLACEHOLDERS,
        ),
        PluginSetting(
            "welcome_when", SettingType.SELECT, default="join", label="Welcome members",
            choices=(
                ("join", "When they join"),
                ("role", "Once they have the role below, for example after verification"),
            ),
            description="With the Verifier plugin, use the second choice, so that people who are never let in are "
                        "not announced. Members who still have to accept the server's rules always do that first.",
        ),
        PluginSetting(
            "wait_role_id", SettingType.ROLE, default=0, label="Role to wait for",
            description="Only used with the second choice above. For Verifier, choose its verified role.",
        ),
        PluginSetting(
            "ping", SettingType.BOOL, default=True, label="Notify the new member",
            description="They get a notification when the welcome message contains {mention}. Nobody else ever does.",
        ),
        PluginSetting(
            "dm_message", SettingType.TEXT, default="", label="Private welcome message",
            description="Optional. Sent to the new member as a direct message, if they allow those. " + PLACEHOLDERS,
        ),
        PluginSetting(
            "goodbye_channel_id", SettingType.CHANNEL, default=0, label="Goodbye channel",
            description="A normal text channel. Without one, no goodbye messages are posted.",
        ),
        PluginSetting(
            "goodbye_message", SettingType.TEXT, default="**{name}** has left **{server}**.",
            label="Goodbye message",
            description="Use {name} here rather than {mention}, which Discord may not be able to show for somebody "
                        "who left.",
        ),
        PluginSetting(
            "style", SettingType.SELECT, default="image", label="Style",
            choices=(
                ("image", "Image card, as designed on the Welcome page"),
                ("card", "Simple card with the member's picture"),
                ("text", "Plain text"),
            ),
            description="An image card is posted below the message. Private messages are always plain text.",
        ),
        PluginSetting(
            "goodbye_style", SettingType.SELECT, default="same", label="Goodbye style",
            choices=(
                ("same", "Same as the welcome message"),
                ("image", "Image card, as designed on the Welcome page"),
                ("card", "Simple card with the member's picture"),
                ("text", "Plain text"),
            ),
        ),
        PluginSetting(
            "card_color", SettingType.STRING, default="#4f46e5", label="Simple card: colour",
            description="A colour code such as #4f46e5.",
        ),
        PluginSetting(
            "image_url", SettingType.STRING, default="", label="Simple card: welcome image",
            description="Optional. An https:// address of an image, shown at the bottom of the simple card.",
        ),
        MEMORY,
    )

    _background: asyncio.Task | None = None

    async def setup(self):
        try:
            self.service = WelcomeService(self)
            await self.service.start()
            await self.ctx.add_cog(WelcomeCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, WelcomeSetup(self))
            self.auto_setup.add_endpoints()
            self._background = asyncio.create_task(self.service.run(), name="welcome-background")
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
