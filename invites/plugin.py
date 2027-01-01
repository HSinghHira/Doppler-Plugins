"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import InvitesCog
from .endpoints import register
from .recipe import InvitesSetup
from .service import MAX_DAYS, InviteService


class InviteTrackerPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "stay_days", SettingType.INT, default=7, label="Days a new member has to stay", min=0, max=MAX_DAYS,
            description="An invite counts once the new member has been here this long. Whoever leaves earlier never "
                        "counts. With 0, invites count right away.",
        ),
        PluginSetting(
            "min_account_days", SettingType.INT, default=7, label="Age of the account in days", min=0, max=MAX_DAYS,
            description="Accounts that were newer than this when they joined never count, which stops people from "
                        "inviting themselves with fresh accounts. 0 turns this off.",
        ),
        PluginSetting(
            "keep_leavers", SettingType.BOOL, default=True, label="Keep counting people who leave later",
            description="If this is off, an invite that already counted is lost when the member leaves the server.",
        ),
        PluginSetting(
            "stack", SettingType.SELECT, default="all", label="Role rewards",
            choices=(
                ("all", "Members keep every reward they reach"),
                ("highest", "Members only have their highest reward"),
            ),
        ),
        PluginSetting(
            "demote", SettingType.BOOL, default=True, label="Take rewards back when invites are lost",
            description="Only roles that Invite Tracker gave are ever taken away.",
        ),
        PluginSetting(
            "who", SettingType.SELECT, default="everyone", label="Who counts",
            choices=(
                ("everyone", "Everyone on the server"),
                ("role", "Only members with the role below, for example after verification"),
                ("always", "Everyone on the server, also before verification"),
            ),
            description="This is for the people who are invited and for those who get rewards. While the Verifier "
                        "plugin is installed, nothing counts with the first choice, so that nobody gets in unverified "
                        "by accident.",
        ),
        PluginSetting(
            "need_role_id", SettingType.ROLE, default=0, label="Role they need",
            description="Only used with the second choice above. For Verifier, choose its verified role.",
        ),
        PluginSetting(
            "announce_channel_id", SettingType.CHANNEL, default=0, label="Channel for rewards",
            description="Posts a message here when a member earns a role. A normal text channel, or none.",
        ),
        PluginSetting(
            "announce_message", SettingType.TEXT,
            default="🎉 {member} earned the **{role}** role. Invites so far: **{invites}**",
            label="Reward message",
            description="You can use {member}, {name}, {role}, {invites} and {server}, and Discord's formatting. "
                        "{member} mentions the member.",
        ),
        PluginSetting(
            "log_channel_id", SettingType.CHANNEL, default=0, label="Log channel for staff",
            description="Shows who invited each new member, who leaves too early and when an invite counts. Choose a "
                        "channel that only staff can see, or none.",
        ),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = InviteService(self)
            await self.service.start()
            await self.ctx.add_cog(InvitesCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, InvitesSetup(self))
            self.auto_setup.add_endpoints()
            self.service.start_tasks()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        # Let running actions finish before Doppler closes the database.
        await self.service.stop()
