"""Entrypoint: settings and registration."""

import asyncio

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import VerifierCog
from .endpoints import register_endpoints
from .recipe import VerifierSetup
from .service import VerifierService
from .views import PanelView, ReviewView, stop_waiting


class VerifierPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "verified_role_id", SettingType.ROLE, default=0, label="Verified role",
            description="Given to members who pass. The bot's own role must be above it.",
        ),
        PluginSetting(
            "check", SettingType.SELECT, default="emoji", label="Check",
            choices=(
                ("emoji", "Emoji challenge"), ("image", "Image captcha"), ("button", "One press of the button"),
            ),
            description="Press three emojis in the right order, or type the five characters from a picture. Both stop "
                        "simple scripts, but not somebody who targets your server.",
        ),
        PluginSetting(
            "review_channel_id", SettingType.CHANNEL, default=0, label="Review channel",
            description="A private staff channel where held members are posted with Approve and Reject buttons.",
        ),
        PluginSetting(
            "reviewer_role_id", SettingType.ROLE, default=0, label="Review staff role",
            description="Members with it can approve held members, or reject and kick them. Administrators always can.",
        ),
        PluginSetting(
            "min_account_days", SettingType.INT, default=7, min=0, max=3650, label="Hold accounts newer than (days)",
            description="Staff decide about accounts younger than this. 0 turns this off.",
        ),
        PluginSetting(
            "hold_without_avatar", SettingType.BOOL, default=False, label="Hold accounts without a profile picture",
            description="Many real newcomers have no picture either, so expect more to review.",
        ),
        PluginSetting(
            "rush_joins", SettingType.INT, default=10, min=0, max=1000, label="Join rush (members per minute)",
            description="When this many join within a minute, they and everyone after them are held until it has "
                        "been calm for 10 minutes. 0 turns this off.",
        ),
        PluginSetting(
            "kick_after_hours", SettingType.INT, default=0, min=0, max=8760, label="Kick unverified after (hours)",
            description="0 turns this off. Members who joined before Verifier was installed and members held for "
                        "staff are never kicked. Anyone already over the limit is kicked after saving.",
        ),
        MEMORY,
    )

    _housekeeping: asyncio.Task | None = None

    async def setup(self):
        try:
            self.service = VerifierService(self)
            self.service.make_panel_view = lambda panel: PanelView(self.service, panel["button"])
            self.service.make_review_view = lambda: ReviewView(self.service)
            await self.service.start()

            await self.ctx.add_cog(VerifierCog(self.service))
            self.ctx.add_view(PanelView(self.service))
            self.ctx.add_view(ReviewView(self.service))
            register_endpoints(self, self.service)
            self.auto_setup = AutoSetup(self, VerifierSetup(self))
            self.auto_setup.add_endpoints()
            self._housekeeping = asyncio.create_task(self.service.run(), name="verifier-housekeeping")
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        # Let running actions finish before the tasks are cancelled and
        # Doppler closes the database.
        await self.auto_setup.stop()
        await self.service.stop()
        stop_waiting()
        if self._housekeeping is not None:
            self._housekeeping.cancel()
            await asyncio.gather(self._housekeeping, return_exceptions=True)
