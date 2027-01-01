"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .access import LIMITS
from .auto_setup import MEMORY, AutoSetup
from .cog import EconomyCog
from .endpoints import register
from .recipe import EconomySetup
from .service import EconomyService
from .wallets import OWN, wallets


def _number(key: str, default: int, label: str, description: str) -> PluginSetting:
    low, high = LIMITS[key]
    return PluginSetting(
        key, SettingType.INT, default=default, label=label, description=description, min=low, max=high
    )


# Where Doppler has coins, it also has settings for these, which count for all plugins.
NAMES = (
    PluginSetting("currency_name", SettingType.STRING, default="coins", label="Name of the coins",
                  description="What members read after an amount, such as coins or gems."),
    PluginSetting("currency_symbol", SettingType.STRING, default="", label="Emoji of the coins",
                  description="Shown before an amount. For an emoji of your server, write it as <:name:id>."),
)


class EconomyPlugin(Plugin):
    SETTINGS = (
        *(NAMES if OWN else ()),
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
        _number("start_coins", 0, "Coins for new members",
                "Once for everybody who joins after you set this, as soon as they take part. 0 turns it off."),
        _number("max_coins", 0, "Most coins a member can have",
                "Wallet and bank together. Whoever has as much earns nothing more. 0 means no limit."),
        PluginSetting(
            "income_auto", SettingType.BOOL, default=False, label="Pay role income by itself",
            description="Otherwise, members pick it up with /collect, which keeps them coming back.",
        ),
        PluginSetting(
            "bank", SettingType.BOOL, default=False, label="Members have a bank account",
            description="With /bank. Coins in the bank cannot be stolen or spent until they are withdrawn.",
        ),
        PluginSetting(
            "rob", SettingType.BOOL, default=False, label="Members can rob each other",
            description="With /rob. Turn the bank on as well, so that members can protect their coins.",
        ),
        _number("rob_wait", 12, "Hours between robberies", "How long a member waits before the next attempt."),
        _number("rob_fail", 50, "How often a robbery fails, in percent", "Whoever is caught pays a fine."),
        _number("rob_share", 30, "Most that can be stolen, in percent", "Of the victim's wallet. The least is 1%."),
        _number("rob_fine", 20, "Fine for being caught, in percent", "Of everything the robber has."),
        _number("rob_safe", 12, "Hours a victim is safe afterwards", "0 lets others rob them right away."),
        _number("rob_least", 100, "Coins both need for a robbery",
                "Nobody robs members who have less, and nobody without something to lose can rob."),
        PluginSetting(
            "rob_immune_role_id", SettingType.ROLE, default=0, label="Role that stays out of robbing",
            description="Members with it can neither rob nor be robbed.",
        ),
        PluginSetting(
            "request_channel_id", SettingType.CHANNEL, default=0, label="Channel for requests to staff",
            description="For items that staff deliver, such as a custom emoji. Without one, requests are only listed "
                        "on the page.",
        ),
        PluginSetting(
            "log_channel_id", SettingType.CHANNEL, default=0, label="Channel for the history",
            description="Posts payments, purchases, robberies and what staff change, about once a minute. Choose a "
                        "channel for staff.",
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
        self.wallets = wallets(self.ctx)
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
