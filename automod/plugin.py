"""Entrypoint: settings and registration.

The folder and ID are still "automod", from when this plugin only had the filters: Doppler
stores settings and data under the ID, and would treat another ID as a different plugin.
"""

import asyncio

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from . import clash
from .auto_setup import MEMORY, AutoSetup
from .checker import Checker
from .cog import CommandsCog, EventsCog
from .config import MAX_RECENT, MAX_TIMEOUT_MINUTES
from .endpoints import register_endpoints
from .messagelog import MessageLog
from .moderation import Moderation
from .recipe import ModerationSetup
from .store import Store


class ModerationPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "log_channel_id", SettingType.CHANNEL, default=0, label="Log channel",
            description="Optional. A private text channel where staff see every warning, punishment and removed "
                        "message.",
        ),
        PluginSetting(
            "dm_member", SettingType.BOOL, default=True, label="Tell members about punishments",
            description="Sends a private message with the reason when somebody is warned by staff, muted, kicked or "
                        "banned.",
        ),
        # ---------------------------------------------------------- filters
        PluginSetting(
            "exempt_role_id", SettingType.ROLE, default=0, label="Role that is never checked",
            description="Optional. Bots, administrators, members with Manage Messages and immune roles are never "
                        "checked either.",
        ),
        PluginSetting(
            "notify", SettingType.BOOL, default=True, label="Tell the member",
            description="Posts a short notice in the channel and deletes it after 10 seconds.",
        ),
        PluginSetting(
            "banned_words", SettingType.TEXT, default="", label="Banned words",
            description="One word or phrase per line, or separated by commas. Only whole words count. Put * at the "
                        "start or end to include longer words: spam* also finds spammer.",
        ),
        PluginSetting(
            "block_invites", SettingType.BOOL, default=True, label="Do not allow invite links",
            description="Invites to this server are always allowed.",
        ),
        PluginSetting(
            "allowed_invites", SettingType.TEXT, default="", label="Allowed invites",
            description="Invite links to other servers that members may post, one per line.",
        ),
        PluginSetting(
            "block_links", SettingType.BOOL, default=False, label="Do not allow links to websites",
            description="Links to Discord itself are always allowed.",
        ),
        PluginSetting(
            "allowed_links", SettingType.TEXT, default="tenor.com\ngiphy.com\nklipy.com", label="Allowed websites",
            description="One per line, such as youtube.com. Their subdomains are included. GIFs that members pick in "
                        "Discord are links too.",
        ),
        PluginSetting(
            "spam_messages", SettingType.INT, default=6, min=0, max=MAX_RECENT, label="Spam: number of messages",
            description="This many messages in a row, within the time below, count as spam. At least 3; 0 turns it "
                        "off.",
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
            "caps_percent", SettingType.INT, default=0, min=0, max=100, label="Capital letters in percent",
            description="Messages with at least this share of capitals. 70 is a good start and 50 the lowest. "
                        "Messages with fewer than 10 letters are left alone. 0 turns it off.",
        ),
        PluginSetting(
            "emoji_limit", SettingType.INT, default=0, min=0, max=100, label="Most emojis in one message",
            description="0 turns it off.",
        ),
        PluginSetting(
            "spoiler_limit", SettingType.INT, default=0, min=0, max=50, label="Most spoilers in one message",
            description="0 turns it off.",
        ),
        PluginSetting("block_zalgo", SettingType.BOOL, default=False, label="Do not allow distorted text"),
        # -------------------------------------------------- repeat offenders
        PluginSetting(
            "timeout_after", SettingType.INT, default=3, min=0, max=20, label="Mute after this many warnings",
            description="Warnings from staff and from filters count together. After a mute, counting starts again. "
                        "0 never mutes anybody automatically.",
        ),
        PluginSetting(
            "timeout_hours", SettingType.INT, default=1, min=1, max=720, label="Mute: warnings within this many hours",
        ),
        PluginSetting(
            "timeout_minutes", SettingType.INT, default=10, min=1, max=MAX_TIMEOUT_MINUTES,
            label="Mute: length in minutes", description="At most 28 days, which is 40320 minutes.",
        ),
        PluginSetting(
            "kick_after", SettingType.INT, default=0, min=0, max=50, label="Kick after this many warnings",
            description="0 never kicks anybody automatically.",
        ),
        PluginSetting(
            "ban_after", SettingType.INT, default=0, min=0, max=50, label="Ban after this many warnings",
            description="0 never bans anybody automatically.",
        ),
        PluginSetting(
            "ban_days", SettingType.INT, default=0, min=0, max=365, label="Ban: length in days",
            description="0 bans for good.",
        ),
        PluginSetting(
            "count_days", SettingType.INT, default=30, min=1, max=365,
            label="Kick and ban: warnings within this many days",
        ),
        # ------------------------------------------------------- stored data
        PluginSetting(
            "log_messages", SettingType.BOOL, default=False, label="Log edited and deleted messages",
            description="While this is on, the bot stores a copy of every new message, because Discord does not say "
                        "what a deleted message was. Turning it off deletes the copies. Tell your members about it.",
        ),
        PluginSetting(
            "message_log_channel_id", SettingType.CHANNEL, default=0, label="Channel for edited and deleted messages",
            description="Optional. A private text channel. Without one, the log channel is used.",
        ),
        PluginSetting(
            "message_days", SettingType.INT, default=7, min=1, max=30,
            label="Keep copies of messages for this many days",
            description="Edits and deletions of older messages are not logged.",
        ),
        PluginSetting(
            "history_days", SettingType.INT, default=365, min=0, max=3650, label="Keep the history for this many days",
            description="Older warnings and punishments are deleted. 0 keeps them until somebody removes them.",
        ),
        # JSON, edited on the page or with /automod: the form has no field for several channels or roles.
        PluginSetting("ignored_channels", SettingType.STRING, default="[]", hidden=True),
        PluginSetting("immune_roles", SettingType.STRING, default="[]", hidden=True),
        PluginSetting("unlogged_channels", SettingType.STRING, default="[]", hidden=True),
        PluginSetting("rules", SettingType.STRING, default="{}", hidden=True),
        MEMORY,
    )

    _background: asyncio.Task | None = None

    async def setup(self):
        try:
            store = Store(self.ctx.db)
            await store.migrate()
            self.moderation = Moderation(self, store)
            self.checker = Checker(self.moderation)
            await self._add_commands()
            await self.ctx.add_cog(
                EventsCog(self.moderation, self.checker, MessageLog(self.moderation, self.checker))
            )
            register_endpoints(self)
            self.auto_setup = AutoSetup(self, ModerationSetup(self))
            self.auto_setup.add_endpoints()
            self._background = asyncio.create_task(self.moderation.run(), name="moderation-background")
        except Exception:
            # Doppler leaves registrations in place when setup() fails, which
            # would make the next attempt fail as well.
            await self.ctx._unregister()
            raise

    async def _add_commands(self):
        cog = CommandsCog(self.moderation, self.checker)
        missing = await clash.taken(self.bot, [command.name for command in cog.get_app_commands()])
        self.moderation.missing = missing
        cog.leave_out(missing)
        await self.ctx.add_cog(cog)
        if missing:
            self.log.warning("%s", await clash.notice(self.bot, missing))

    async def teardown(self):
        await self.auto_setup.stop()
        # Let running work finish before Doppler closes the database.
        if not await self.moderation.work.stop(10):
            self.log.warning("Stopped while something was still running.")
        if self._background is not None:
            self._background.cancel()
            await asyncio.gather(self._background, return_exceptions=True)
