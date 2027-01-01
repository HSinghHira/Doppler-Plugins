"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import IssuesCog
from .endpoints import register
from .recipe import IssuesSetup
from .service import IssueService


class GitHubIssuesPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "github_token", SettingType.SECRET, label="GitHub: token",
            description="A fine-grained personal access token with read and write access to Issues.",
        ),
        PluginSetting(
            "repository", SettingType.STRING, default="", label="GitHub: repository",
            description="As owner/name. Issues are written here.",
        ),
        PluginSetting(
            "approval", SettingType.SELECT, default="members", label="Staff check reports first",
            choices=(("members", "Yes, but reports by staff go straight to GitHub"),
                     ("nobody", "No, every report goes straight to GitHub")),
            description="Without a check, anybody who may report can write into your repository.",
        ),
        PluginSetting(
            "review_channel_id", SettingType.CHANNEL, default=0, label="Channel for reports to check",
            description="A private channel where staff approve or reject reports. They can always do so on this page, "
                        "too.",
        ),
        PluginSetting(
            "staff_role_id", SettingType.ROLE, default=0, label="Staff role",
            description="May check reports and turn messages into issues. People with Manage Server always may.",
        ),
        PluginSetting(
            "reporter_role_id", SettingType.ROLE, default=0, label="Who can report",
            description="Only members with this role. Without one, everybody can.",
        ),
        PluginSetting(
            "daily_limit", SettingType.INT, default=5, min=1, max=50, label="Reports per member in 24 hours",
            description="Does not apply to staff.",
        ),
        PluginSetting(
            "log_channel_id", SettingType.CHANNEL, default=0, label="Channel that lists the issues",
            description="Each new issue is posted here, and the post shows when it is closed. Everybody who can see "
                        "the channel can read the titles, also those from a private repository.",
        ),
        PluginSetting(
            "show_name", SettingType.BOOL, default=False, label="Show who reported it on GitHub",
            description="Adds the member's name on this server to the issue. In a public repository, everybody can "
                        "read it. The form tells members about it.",
        ),
        PluginSetting(
            "tell_reporter", SettingType.BOOL, default=True, label="Keep members up to date",
            description="Sends them a direct message when staff decide about their report and when the issue is "
                        "closed.",
        ),
        MEMORY,
    )

    async def setup(self):
        cog = None
        try:
            self.service = IssueService(self)
            await self.service.start()
            cog = IssuesCog(self.service)
            await self.ctx.add_cog(cog)
            register(self, self.service)
            self.auto_setup = AutoSetup(self, IssuesSetup(self))
            self.auto_setup.add_endpoints()
            self.service.begin()
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            if cog is not None:
                cog.withdraw()
            await self.ctx._unregister()
            raise

    async def teardown(self):
        await self.auto_setup.stop()
        # Let running actions finish before Doppler closes the database.
        await self.service.stop()
