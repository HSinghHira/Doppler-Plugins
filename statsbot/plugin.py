"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import StatsBotCog
from .endpoints import register
from .recipe import StatsBotSetup
from .service import StatsService


class StatsBotPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "timezone", SettingType.STRING, default="UTC", label="Time zone",
            description="Decides when a day begins and which hours are busy, such as Europe/Berlin or Asia/Kolkata. "
                        "Set it first: what was counted before keeps its old hours.",
        ),
        PluginSetting(
            "count_alone", SettingType.BOOL, default=False, label="Count voice time of members who are alone",
            description="Otherwise it only counts while at least two people are in the channel. The server's AFK "
                        "channel never counts.",
        ),
        PluginSetting(
            "count_deafened", SettingType.BOOL, default=False, label="Count voice time of members who are deafened",
            description="They hear nothing, so they are usually away.",
        ),
        PluginSetting(
            "public", SettingType.BOOL, default=True, label="Everybody sees the answers to /stats",
            description="Turn it off to show them only to whoever asked. Channels that not everybody there can see "
                        "are left out of public answers.",
        ),
        PluginSetting(
            "keep_days", SettingType.SELECT, default="365", label="Keep the numbers for",
            choices=(("90", "90 days"), ("180", "180 days"), ("365", "1 year"), ("730", "2 years"), ("0", "Ever")),
            description="Older ones are deleted every night and cannot be brought back.",
        ),
        PluginSetting(
            "report", SettingType.SELECT, default="off", label="Report",
            choices=(("off", "None"), ("weekly", "Every Monday, about the last week"),
                     ("monthly", "On the first of the month, about the last month")),
        ),
        PluginSetting(
            "report_channel_id", SettingType.CHANNEL, default=0, label="Channel for the report",
            description="A normal text channel. Channels that not everybody there can see are left out of the report.",
        ),
        PluginSetting(
            "report_hour", SettingType.INT, default=9, min=0, max=23, label="Hour of the report",
            description="From 0 to 23, in the time zone above.",
        ),
        PluginSetting(
            "report_members", SettingType.BOOL, default=True, label="Name the most active members in the report",
            description="They are not notified.",
        ),
        PluginSetting(
            "need_role_id", SettingType.ROLE, default=0, label="Role they need for activity roles",
            description="Only members with this role get activity roles. With Verifier, choose its verified role.",
        ),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = StatsService(self)
            await self.service.start()
            await self.ctx.add_cog(StatsBotCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, StatsBotSetup(self))
            self.auto_setup.add_endpoints()
            self.service.begin()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        # Write down the last minute before Doppler closes the database.
        await self.service.stop()
