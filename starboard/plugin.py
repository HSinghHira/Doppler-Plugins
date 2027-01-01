"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import StarboardCog
from .endpoints import register
from .recipe import StarboardSetup
from .service import StarboardService


class StarboardPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "channel_id", SettingType.CHANNEL, default=0, label="Highlights channel",
            description="Popular messages are reposted here. Messages that were reposted earlier stay where they are.",
        ),
        PluginSetting(
            "threshold", SettingType.INT, default=3, min=1, max=100, label="Stars a message needs",
            description="How many different members have to react.",
        ),
        PluginSetting(
            "emojis", SettingType.STRING, default="⭐", label="Emojis that count",
            description="Up to 5, with a space between them. Write this server's own emojis as :name:. "
                        "A member counts once, however many of them they use.",
        ),
        PluginSetting(
            "self_stars", SettingType.BOOL, default=False, label="Count members who star their own message",
        ),
        PluginSetting(
            "max_days", SettingType.INT, default=30, min=0, max=3650, label="Oldest message, in days",
            description="Older messages are not reposted, however many stars they get. 0 allows any age.",
        ),
        PluginSetting(
            "drop", SettingType.BOOL, default=False, label="Take messages down when they have too few stars again",
            description="Otherwise they stay until nobody stars them any more.",
        ),
        PluginSetting(
            "keep_deleted", SettingType.BOOL, default=False, label="Keep messages whose original is deleted",
            description="Then a message that a moderator deletes stays highlighted, without its pictures.",
        ),
        PluginSetting(
            "bots", SettingType.BOOL, default=False, label="Repost messages written by bots",
        ),
        PluginSetting(
            "private", SettingType.BOOL, default=False, label="Include channels that not everybody here can see",
            description="Normally, messages are left out when somebody who sees the highlights channel cannot see "
                        "where they come from, such as a staff channel.",
        ),
        PluginSetting(
            "hidden_role_id", SettingType.ROLE, default=0, label="Role that is never reposted",
            description="For members who do not want to appear.",
        ),
        PluginSetting("ignored", SettingType.STRING, default="[]", hidden=True),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = StarboardService(self)
            await self.service.start()
            await self.ctx.add_cog(StarboardCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, StarboardSetup(self))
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
