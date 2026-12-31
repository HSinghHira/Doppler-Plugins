"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .cog import AutoModCog
from .service import MAX_RECENT, MAX_TIMEOUT_MINUTES, AutoModService


class AutoModPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "log_channel_id", SettingType.CHANNEL, default=0, label="Log channel",
            description="Optional. A private text channel where staff see every removed message and why.",
        ),
        PluginSetting(
            "exempt_role_id", SettingType.ROLE, default=0, label="Role that is never checked",
            description="Optional. Bots, administrators and members with Manage Messages are never checked either. "
                        "Use /automod ignore to leave out channels.",
        ),
        PluginSetting(
            "banned_words", SettingType.TEXT, default="", label="Banned words",
            description="One word or phrase per line, or separated by commas. Only whole words count. Put * at the "
                        "start or end to include longer words: spam* also finds spammer.",
        ),
        PluginSetting(
            "block_invites", SettingType.BOOL, default=True, label="Remove invite links",
            description="Invites to this server are always allowed.",
        ),
        PluginSetting(
            "allowed_invites", SettingType.TEXT, default="", label="Allowed invites",
            description="Invite links to other servers that members may post, one per line.",
        ),
        PluginSetting(
            "spam_messages", SettingType.INT, default=6, min=0, max=MAX_RECENT, label="Spam: number of messages",
            description="This many messages in a row, within the time below, are removed. At least 3; 0 turns it off.",
        ),
        PluginSetting(
            "spam_seconds", SettingType.INT, default=5, min=1, max=60, label="Spam: within this many seconds",
        ),
        PluginSetting(
            "repeat_limit", SettingType.INT, default=4, min=0, max=20, label="Same message repeated",
            description="How often a member may not send the same message or file within 30 seconds, in any channel. "
                        "At least 2; 0 turns it off.",
        ),
        PluginSetting(
            "mention_limit", SettingType.INT, default=8, min=0, max=50, label="Most mentions in one message",
            description="Members and roles count. 0 turns it off.",
        ),
        PluginSetting(
            "notify", SettingType.BOOL, default=True, label="Tell the member",
            description="Posts a short notice in the channel and deletes it after 10 seconds.",
        ),
        PluginSetting(
            "timeout_after", SettingType.INT, default=3, min=0, max=20, label="Timeout after this many violations",
            description="Counted over the last hour. 0 only removes messages and never times anybody out.",
        ),
        PluginSetting(
            "timeout_minutes", SettingType.INT, default=10, min=1, max=MAX_TIMEOUT_MINUTES,
            label="Timeout length in minutes", description="Discord allows at most 28 days, which is 40320 minutes.",
        ),
        # A JSON list, changed with /automod ignore: the form has no field for several channels.
        PluginSetting("ignored_channels", SettingType.STRING, default="[]", hidden=True),
    )

    async def setup(self):
        # Nothing to undo on failure or in teardown(): the cog is the only thing
        # that is registered, and there are no tasks or tables.
        await self.ctx.add_cog(AutoModCog(AutoModService(self)))
