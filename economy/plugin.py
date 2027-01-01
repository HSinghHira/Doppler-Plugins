"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .access import LIMITS
from .auto_setup import MEMORY, AutoSetup
from .cog import EconomyCog
from .endpoints import register
from .recipe import EconomySetup
from .service import EconomyService


def _number(key: str, default: int, label: str, description: str) -> PluginSetting:
    low, high = LIMITS[key]
    return PluginSetting(
        key, SettingType.INT, default=default, label=label, description=description, min=low, max=high
    )


class EconomyPlugin(Plugin):
    SETTINGS = (
        _number("chat_min", 5, "Fewest coins for a message", "Each message earns a random number of coins."),
        _number("chat_max", 15, "Most coins for a message", "Set both to 0 to give no coins for messages."),
        _number("chat_wait", 60, "Seconds between messages that count", "Messages in between earn nothing."),
        _number(
            "voice_coins", 10, "Coins for 10 minutes in a voice channel",
            "For members who are with at least one other person and not deafened. 0 turns it off.",
        ),
        _number("daily_coins", 100, "Daily reward", "Coins for /daily, once every 20 hours. 0 turns it off."),
        _number(
            "streak_bonus", 10, "Extra coins for each day in a row",
            "Added to the daily reward from the second day on. Two days without /daily start over.",
        ),
        _number("streak_days", 7, "Days until the daily reward stops growing", "After that it stays the same."),
        PluginSetting(
            "allow_pay", SettingType.BOOL, default=True, label="Members can pay each other",
            description="With /pay.",
        ),
        PluginSetting(
            "who", SettingType.SELECT, default="everyone", label="Who takes part",
            choices=(
                ("everyone", "Everyone on the server"),
                ("role", "Only members with the role below, for example after verification"),
                ("always", "Everyone on the server, also before verification"),
            ),
            description="While the Verifier plugin is installed, the shop stays closed with the first choice, so that "
                        "nobody gets in unverified by accident.",
        ),
        PluginSetting(
            "need_role_id", SettingType.ROLE, default=0, label="Role they need",
            description="Only used with the second choice above. For Verifier, choose its verified role.",
        ),
        MEMORY,
    )

    async def setup(self):
        self.service = EconomyService(self)
        try:
            await self.service.start()
            await self.ctx.add_cog(EconomyCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, EconomySetup(self))
            self.auto_setup.add_endpoints()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.service.stop()
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        # Let running purchases finish before Doppler closes the database.
        await self.service.stop()
