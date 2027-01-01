"""Entrypoint: settings and registration."""

import asyncio

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import ServerLogCog
from .recipe import ServerLogSetup
from .service import ServerLogService


class ServerLogPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "log_channel_id", SettingType.CHANNEL, default=0, label="Log channel",
            description="A text channel that only staff can see. Nothing is logged until you choose one.",
        ),
        PluginSetting("log_joins", SettingType.BOOL, default=True, label="Members joining"),
        PluginSetting(
            "log_leaves", SettingType.BOOL, default=True, label="Members leaving",
            description="Also says when somebody was kicked or banned.",
        ),
        PluginSetting(
            "log_member_roles", SettingType.BOOL, default=True, label="Members' roles",
            description="Roles given to or taken from a member.",
        ),
        PluginSetting(
            "log_names", SettingType.BOOL, default=True, label="Members' names",
            description="Nicknames, display names and usernames.",
        ),
        PluginSetting(
            "log_roles", SettingType.BOOL, default=True, label="Server roles",
            description="Roles created, deleted or changed, including their permissions.",
        ),
        PluginSetting(
            "log_channels", SettingType.BOOL, default=True, label="Channels",
            description="Channels and categories created, deleted or changed, including who can see them.",
        ),
        PluginSetting(
            "log_voice", SettingType.BOOL, default=False, label="Voice channels",
            description="Members joining, leaving and switching voice channels. This can be a lot on a busy server.",
        ),
        PluginSetting(
            "log_bot_changes", SettingType.BOOL, default=True, label="Include changes made by bots",
            description="Turn this off to leave out role, nickname and channel changes made by any bot, this one "
                        "included. The bot needs View Audit Log to tell who made a change.",
        ),
        PluginSetting(
            "ignored_category_id", SettingType.CATEGORY, default=0, label="Category to leave out",
            description="Optional. Changes to channels in it are not logged, for example where temporary voice "
                        "channels come and go.",
        ),
        MEMORY,
    )

    _background: asyncio.Task | None = None

    async def setup(self):
        try:
            self.service = ServerLogService(self)
            self.auto_setup = AutoSetup(self, ServerLogSetup(self))
            await self.ctx.add_cog(ServerLogCog(self.service, self.auto_setup))
            self._background = asyncio.create_task(self.service.run(), name="serverlog-background")
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        await self.service.stop()
        if self._background is not None:
            # Whatever was noted before the unload still gets sent, if Discord answers.
            if self.bot.is_ready():
                await asyncio.wait([self._background], timeout=5)
            self._background.cancel()
            await asyncio.gather(self._background, return_exceptions=True)
