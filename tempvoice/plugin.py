"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import VoiceCog
from .endpoints import register
from .recipe import VoiceSetup
from .service import VoiceService
from .views import PanelView, controls_embed, controls_view, panel_embed, stop_waiting


class TempVoicePlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "empty_seconds", SettingType.INT, default=5, min=0, max=3600,
            label="Delete empty channels after, in seconds",
            description="A few seconds let somebody come back whose connection dropped. 0 deletes them at once.",
        ),
        PluginSetting(
            "owner_gone", SettingType.SELECT, default="claim", label="When the owner leaves and others stay",
            choices=(
                ("claim", "Anybody in the channel can claim it"),
                ("pass", "It goes to whoever has been there the longest"),
                ("keep", "It stays theirs"),
            ),
        ),
        PluginSetting(
            "owner_gone_minutes", SettingType.INT, default=5, min=0, max=1440,
            label="How long an owner may be away, in minutes",
            description="After this, the channel can be claimed or goes to somebody else.",
        ),
        PluginSetting(
            "cooldown", SettingType.INT, default=30, min=0, max=3600, label="Wait between new channels, in seconds",
            description="How long a member has to wait before they can create another channel.",
        ),
        PluginSetting(
            "remember", SettingType.BOOL, default=True, label="Remember what members choose",
            description="The name, limit, quality, lock and lists of a member's last channel also apply to their "
                        "next one.",
        ),
        PluginSetting(
            "panel", SettingType.BOOL, default=True, label="Post the control panel",
            description="Puts the buttons in the chat of every new channel. The /voice commands work either way.",
        ),
        PluginSetting(
            "words", SettingType.TEXT, default="", label="Words that names and statuses must not contain",
            description="Separated by commas or lines. Only whole words are found; write *word* to find it inside "
                        "others, too. Links are never allowed.",
        ),
        PluginSetting(
            "staff_role_id", SettingType.ROLE, default=0, label="Staff role",
            description="Can join and control every channel created from now on, and cannot be kept out. Members with "
                        "Manage Channels can control them, too.",
        ),
        PluginSetting(
            "denied_role_id", SettingType.ROLE, default=0, label="Role that may not create channels",
            description="For members who misused them.",
        ),
        PluginSetting(
            "log_channel_id", SettingType.CHANNEL, default=0, label="Log channel for staff",
            description="Notes who created a channel, and when it was deleted. Leave empty for no notes.",
        ),
        PluginSetting("controls", SettingType.STRING, default="", label="Control message", hidden=True),
        MEMORY,
    )

    async def setup(self):
        try:
            self.service = VoiceService(self)
            self.service.make_panel_view = lambda room: PanelView(self.service, room)
            self.service.make_panel_embed = panel_embed
            self.service.make_controls = lambda: (controls_embed(), controls_view(self.service))
            await self.service.start()
            await self.ctx.add_cog(VoiceCog(self.service))
            self.ctx.add_view(PanelView(self.service))
            register(self, self.service)
            self.auto_setup = AutoSetup(self, VoiceSetup(self))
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
        stop_waiting()
