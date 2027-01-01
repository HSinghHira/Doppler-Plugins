"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import LevelsCog
from .endpoints import register
from .recipe import LevelsSetup
from .service import LevelsService


class LevelsPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "announce", SettingType.SELECT, default="current", label="Announce level-ups",
            choices=(
                ("off", "Nowhere"),
                ("current", "In the channel where the member is chatting"),
                ("private", "In a private message to the member"),
                ("channel", "In the channel below"),
            ),
        ),
        PluginSetting(
            "announce_channel_id", SettingType.CHANNEL, default=0, label="Level-up channel",
            description="Only used with the last choice above. A normal text channel.",
        ),
        PluginSetting(
            "announce_message", SettingType.TEXT, default="Well done {player}, you are now **level {level}**!",
            label="Level-up message",
            description="You can use {player}, {level}, {rank}, {total}, {messages}, {name} and {server}, and "
                        "Discord's formatting. {player} mentions the member.",
        ),
        PluginSetting(
            "announce_style", SettingType.SELECT, default="image", label="Level-up style",
            choices=(
                ("image", "The message with an image, as designed under Cards"),
                ("text", "Only the message"),
            ),
        ),
        PluginSetting(
            "ping", SettingType.BOOL, default=True, label="Notify the member",
            description="They get a notification when the level-up message contains {player}. Nobody else ever does.",
        ),
        PluginSetting(
            "xp_rate", SettingType.SELECT, default="1", label="XP rate",
            choices=(
                ("0.25", "x0.25"), ("0.5", "x0.5"), ("0.75", "x0.75"), ("1", "x1 (15 to 25 XP)"), ("1.5", "x1.5"),
                ("2", "x2"), ("2.5", "x2.5"), ("3", "x3"),
            ),
            description="How much XP a message is worth. Members earn XP once per minute at most.",
        ),
        PluginSetting(
            "stack", SettingType.SELECT, default="all", label="Role rewards",
            choices=(
                ("all", "Members keep every reward they reach"),
                ("highest", "Members only have their highest reward"),
            ),
        ),
        PluginSetting(
            "demote", SettingType.BOOL, default=True, label="Take rewards back when XP is removed",
            description="Only roles that Levels gave are ever taken away.",
        ),
        PluginSetting(
            "who", SettingType.SELECT, default="everyone", label="Who takes part",
            choices=(
                ("everyone", "Everyone on the server"),
                ("role", "Only members with the role below, for example after verification"),
                ("always", "Everyone on the server, also before verification"),
            ),
            description="While the Verifier plugin is installed, the first choice gives no role rewards, so that "
                        "nobody gets in unverified by accident.",
        ),
        PluginSetting(
            "need_role_id", SettingType.ROLE, default=0, label="Role they need",
            description="Only used with the second choice above. For Verifier, choose its verified role.",
        ),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = LevelsService(self)
            await self.service.start()
            await self.ctx.add_cog(LevelsCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, LevelsSetup(self))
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
