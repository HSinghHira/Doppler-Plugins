"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import BirthdaysCog
from .endpoints import register
from .messages import DEFAULT
from .recipe import Birthdays
from .service import BirthdayService


class BirthdaysPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "channel_id", SettingType.CHANNEL, default=0, label="Channel",
            description="Where birthdays are announced. Without one, nothing is posted.",
        ),
        PluginSetting(
            "time", SettingType.SELECT, default="09:00", label="Time of day",
            choices=tuple((f"{hour:02}:00", f"{hour:02}:00") for hour in range(24)),
            description="Nothing is posted on days without a birthday.",
        ),
        PluginSetting(
            "timezone", SettingType.STRING, default="UTC", label="Time zone",
            description="Such as Europe/Berlin or America/New_York. Birthdays begin and end at midnight there.",
        ),
        PluginSetting(
            "role_id", SettingType.ROLE, default=0, label="Role for the day",
            description="Optional. Members have it from midnight to midnight. It cannot have staff permissions.",
        ),
        PluginSetting(
            "message", SettingType.TEXT, default=DEFAULT, label="Message",
            description="You can use {members}, {names}, {count} and {server}, and Discord's formatting. Everybody "
                        "who has their birthday that day is in the same message.",
        ),
        PluginSetting(
            "style", SettingType.SELECT, default="card", label="Style",
            choices=(("card", "Card, with the member's picture if there is only one"), ("text", "Plain text")),
        ),
        PluginSetting(
            "ages", SettingType.BOOL, default=True, label="Show how old members turn",
            description="Only for those who entered the year they were born in, which is optional.",
        ),
        PluginSetting(
            "ping", SettingType.BOOL, default=True, label="Notify the members whose birthday it is",
        ),
        PluginSetting(
            "notify_role_id", SettingType.ROLE, default=0, label="Role to notify",
            description="Optional. Is mentioned in the message, for members who want to congratulate.",
        ),
        PluginSetting(
            "leap", SettingType.SELECT, default="before", label="Birthdays on 29 February, in other years",
            choices=(("before", "Are celebrated on 28 February"), ("after", "Are celebrated on 1 March")),
        ),
        PluginSetting(
            "who", SettingType.SELECT, default="everyone", label="Who is celebrated",
            choices=(
                ("everyone", "Everyone on the server"),
                ("role", "Only members with the role below, for example after verification"),
                ("always", "Everyone on the server, also before verification"),
            ),
            description="While the Verifier plugin is installed, nobody is celebrated with the first choice, so that "
                        "nobody is announced or gets a role unverified by accident.",
        ),
        PluginSetting(
            "need_role_id", SettingType.ROLE, default=0, label="Role they need",
            description="Only used with the second choice above. For Verifier, choose its verified role.",
        ),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = BirthdayService(self)
            await self.service.start()
            await self.ctx.add_cog(BirthdaysCog(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, Birthdays(self))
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
