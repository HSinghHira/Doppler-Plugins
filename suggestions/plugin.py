"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import SuggestionsCog
from .endpoints import register
from .recipe import SuggestionsSetup
from .service import SuggestionService


class SuggestionsPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "channel_id", SettingType.CHANNEL, default=0, label="Channel for ideas",
            description="Each idea is posted here, with buttons to vote. Only members who can see the channel can "
                        "send ideas.",
        ),
        PluginSetting(
            "threads", SettingType.BOOL, default=True, label="Open a thread for each idea",
            description="So that members can talk about it. The bot needs Create Public Threads.",
        ),
        PluginSetting(
            "show_author", SettingType.BOOL, default=True, label="Show who had the idea",
            description="Otherwise only staff can see it. Ideas that were already sent stay as they are.",
        ),
        PluginSetting(
            "categories", SettingType.STRING, default="", label="Categories",
            description="Separated by commas, for example: Server, Events, Bot. Members choose one in the form. "
                        "Leave empty for none.",
        ),
        PluginSetting(
            "staff_role_id", SettingType.ROLE, default=0, label="Staff role",
            description="May decide about ideas. People with Manage Server always may.",
        ),
        PluginSetting(
            "author_role_id", SettingType.ROLE, default=0, label="Who can send ideas",
            description="Only members with this role. Without one, everybody can.",
        ),
        PluginSetting(
            "voter_role_id", SettingType.ROLE, default=0, label="Who can vote",
            description="Only members with this role. Without one, everybody can.",
        ),
        PluginSetting(
            "daily_limit", SettingType.INT, default=3, min=1, max=50, label="Ideas per member in 24 hours",
            description="Does not apply to staff.",
        ),
        PluginSetting(
            "check_first", SettingType.BOOL, default=False, label="Staff check ideas before others see them",
            description="Ideas by staff are posted right away.",
        ),
        PluginSetting(
            "review_channel_id", SettingType.CHANNEL, default=0, label="Channel for ideas to check",
            description="A private channel where staff let ideas through or decline them. They can always do so on "
                        "this page, too.",
        ),
        PluginSetting(
            "decision_channel_id", SettingType.CHANNEL, default=0, label="Channel for decisions",
            description="Each decision is also announced here.",
        ),
        PluginSetting(
            "tell_author", SettingType.BOOL, default=True, label="Keep authors up to date",
            description="Sends them a direct message when staff decide about their idea and when it is done.",
        ),
        PluginSetting(
            "github_auto", SettingType.BOOL, default=False, label="Send every approved idea to GitHub",
            description="Needs the GitHub Issues Writer plugin. Without this, staff choose for each idea.",
        ),
        PluginSetting(
            "github_form", SettingType.STRING, default="Feature request", label="Form in GitHub Issues Writer",
            description="Issues get the labels and the repository of this form.",
        ),
        MEMORY,
    )

    async def setup(self):
        cog = None
        try:
            self.service = SuggestionService(self)
            await self.service.start()
            cog = SuggestionsCog(self.service)
            await self.ctx.add_cog(cog)
            register(self, self.service)
            self.auto_setup = AutoSetup(self, SuggestionsSetup(self))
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
