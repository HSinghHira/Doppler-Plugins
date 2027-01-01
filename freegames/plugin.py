"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import GamesCog
from .endpoints import register
from .recipe import FreeGames
from .service import GamesService
from .stores import STORES


class FreeGamesPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "channel_id", SettingType.CHANNEL, default=0, label="Channel",
            description="Where the daily message appears. Nothing is posted until you choose one.",
        ),
        PluginSetting(
            "time", SettingType.SELECT, default="17:00", label="Time of day",
            choices=tuple((f"{hour:02}:00", f"{hour:02}:00") for hour in range(24)),
            description="Epic Games changes its free games at 16:00 UTC in winter and 15:00 UTC in summer.",
        ),
        PluginSetting(
            "timezone", SettingType.STRING, default="UTC", label="Time zone",
            description="Such as Europe/Berlin or America/New_York.",
        ),
        PluginSetting(
            "role_id", SettingType.ROLE, default=0, label="Role to notify",
            description="Optional. Is mentioned in the daily message.",
        ),
        PluginSetting(
            "only_new", SettingType.BOOL, default=False, label="Only post new games",
            description="Leaves out games that were in an earlier message, and posts nothing on days without new ones. "
                        "Otherwise every message lists all games that are free that day.",
        ),
        PluginSetting(
            "extras", SettingType.BOOL, default=False, label="Include DLC and in-game items",
            description="Otherwise only whole games are listed.",
        ),
        PluginSetting(
            "per_store", SettingType.INT, default=8, min=1, max=20, label="Most games per store",
            description="itch.io alone often has more than 10. The message says how many were left out.",
        ),
        PluginSetting(
            "picture", SettingType.BOOL, default=True, label="Show a picture",
            description="A large picture of one of the games below the list.",
        ),
        PluginSetting(
            "replace", SettingType.BOOL, default=False, label="Delete the previous message",
            description="Keeps only the newest list in the channel.",
        ),
        *(PluginSetting(f"store_{store}", SettingType.BOOL, default=True, label=f"Store: {shop.name}")
          for store, shop in STORES.items()),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = GamesService(self)
            await self.service.start()
            await self.ctx.add_cog(GamesCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, FreeGames(self))
            self.auto_setup.add_endpoints()
            self.service.begin()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        await self.service.stop()
