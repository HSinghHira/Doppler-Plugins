"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import GuardCog
from .endpoints import register
from .recipe import GuardSetup
from .service import NOTICE, TRUSTED, GuardService

TOLD = ("Your account wrote in a channel of **{server}** that only hacked accounts write in. If this was not you, "
        "change your Discord password and turn on two-factor authentication. Then ask the staff to let you back in.")


def limit(key: str, default: int, label: str) -> PluginSetting:
    return PluginSetting(f"max_{key}", SettingType.INT, default=default, min=0, max=100, label=label,
                         description="Stop the account at this many. 0 sets no limit.")


class GuardPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "log_channel_id", SettingType.CHANNEL, default=0, label="Channel for alerts",
            description="A private channel for staff.",
        ),
        PluginSetting(
            "alert_role_id", SettingType.ROLE, default=0, label="Role to notify",
            description="Notified when a staff account is stopped or many members join at once, but not for every "
                        "account in the trap.",
        ),
        PluginSetting(
            "tell_owner", SettingType.BOOL, default=True, label="Also send the owner of the server a direct message",
            description="When a staff account is stopped. It arrives even if the channel for alerts was deleted.",
        ),
        PluginSetting(
            "trap_channel_id", SettingType.CHANNEL, default=0, label="Trap channel",
            description="Whoever writes here is dealt with right away, so choose a channel that is used for nothing "
                        "else. The bot posts a warning in it.",
        ),
        PluginSetting(
            "trap_action", SettingType.SELECT, default="timeout", label="What happens to a caught account",
            choices=(("timeout", "Timed out"), ("softban", "Removed, but can come back with a new invite"),
                     ("ban", "Banned")),
            description="Accounts with staff roles lose those roles and are timed out instead, until somebody gives "
                        "them back.",
        ),
        PluginSetting(
            "trap_days", SettingType.INT, default=7, min=1, max=27, label="Days of the timeout",
            description="Staff can end it earlier.",
        ),
        PluginSetting(
            "cleanup_minutes", SettingType.INT, default=60, min=0, max=1440,
            label="Delete their messages of the last minutes",
            description="In all channels. 0 deletes only the one in the trap channel.",
        ),
        PluginSetting(
            "trap_message", SettingType.TEXT, default=TOLD, label="Direct message to a caught account",
            description="{server} is filled in. Leave it empty to send nothing.",
        ),
        PluginSetting(
            "staff_action", SettingType.SELECT, default="pause", label="What happens to a staff account at its limit",
            choices=(("pause", "Take its staff roles away and time it out"), ("alert", "Only send an alert")),
            description="Staff roles are given back with one button.",
        ),
        PluginSetting(
            "window_minutes", SettingType.INT, default=10, min=1, max=60, label="Count the last minutes",
            description="The limits below are for this time.",
        ),
        limit("channels_deleted", 4, "Deleted channels"),
        limit("roles_deleted", 4, "Deleted roles"),
        limit("bans", 10, "Banned members"),
        limit("kicks", 10, "Kicked members"),
        limit("channels_created", 15, "New channels"),
        limit("webhooks_created", 5, "New webhooks"),
        PluginSetting(
            "raid_start", SettingType.SELECT, default="auto", label="When many members join at once",
            choices=(("auto", "Turn raid mode on"), ("alert", "Only send an alert"), ("off", "Do nothing")),
            description="You can always turn raid mode on by hand.",
        ),
        PluginSetting(
            "raid_joins", SettingType.INT, default=10, min=3, max=1000, label="Members who join",
            description="This many within the time below count as a rush.",
        ),
        PluginSetting(
            "raid_seconds", SettingType.INT, default=60, min=10, max=600, label="Within how many seconds",
        ),
        PluginSetting(
            "raid_minutes", SettingType.INT, default=30, min=5, max=1430,
            label="Minutes until raid mode ends by itself",
            description="Everything is then put back as it was. Staff can end it earlier.",
        ),
        PluginSetting(
            "raid_invites", SettingType.BOOL, default=True, label="Pause invites during raid mode",
            description="Nobody new can join. The links stay and work again afterwards.",
        ),
        PluginSetting(
            "raid_slowmode", SettingType.INT, default=10, min=0, max=21600,
            label="Slow mode during raid mode, in seconds",
            description="How long members wait between two messages, in every channel they can write in. 0 changes "
                        "nothing.",
        ),
        PluginSetting(NOTICE, SettingType.STRING, default="", hidden=True),
        PluginSetting(TRUSTED, SettingType.STRING, default="[]", hidden=True),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = GuardService(self)
            await self.service.start()
            await self.ctx.add_cog(GuardCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, GuardSetup(self))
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
