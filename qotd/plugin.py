"""Entrypoint: settings and registration."""

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

from .auto_setup import MEMORY, AutoSetup
from .cog import QotdCog
from .endpoints import register
from .messages import THREAD, TITLE
from .recipe import QotdSetup
from .schedule import EVERY_DAY, MAX_EVERY
from .service import QotdService


class QotdPlugin(Plugin):
    SETTINGS = (
        PluginSetting(
            "channel_id", SettingType.CHANNEL, default=0, label="Channel for questions",
            description="A text channel, or a forum, in which every question becomes a post. Nothing is asked until "
                        "you choose one.",
        ),
        PluginSetting(
            "answers_in", SettingType.SELECT, default="thread", label="Where members answer",
            choices=(("thread", "In a thread below each question"), ("channel", "In the channel itself")),
            description="In a forum, members always answer in the post.",
        ),
        PluginSetting(
            "times", SettingType.STRING, default="12:00", label="Times",
            description="Up to three a day, such as 9:00, 18:30.",
        ),
        PluginSetting(
            "timezone", SettingType.STRING, default="UTC", label="Time zone",
            description="Such as Europe/Berlin or America/New_York.",
        ),
        PluginSetting(
            "repeat", SettingType.SELECT, default="weeks", label="Days",
            choices=(("weeks", "On the days of the week below"), ("days", "Every so many days")),
        ),
        PluginSetting(
            "weekdays", SettingType.STRING, default=EVERY_DAY, label="Days of the week",
            description="Such as Mon, Wed, Fri. Only used with the first choice above.",
        ),
        PluginSetting(
            "every", SettingType.INT, default=1, min=1, max=MAX_EVERY, label="Every how many weeks or days",
            description="1 is every week, or every day. Counted from the next question after you change the schedule.",
        ),
        PluginSetting(
            "ping_role_id", SettingType.ROLE, default=0, label="Role to notify",
            description="Optional. Is mentioned with every question.",
        ),
        PluginSetting(
            "title", SettingType.STRING, default=TITLE, label="Title above each question",
        ),
        PluginSetting(
            "thread_name", SettingType.STRING, default=THREAD, label="Name of the thread or post",
            description="You can use {number} and {question}.",
        ),
        PluginSetting(
            "slowmode", SettingType.SELECT, default="0", label="Slow mode in threads",
            choices=(("0", "Off"), ("10", "10 seconds"), ("30", "30 seconds"), ("60", "1 minute"),
                     ("300", "5 minutes"), ("3600", "1 hour"), ("21600", "6 hours")),
        ),
        PluginSetting(
            "pin", SettingType.BOOL, default=False, label="Pin the newest question",
            description="And take the pin off the one before. The bot needs Pin Messages.",
        ),
        PluginSetting(
            "lock_old", SettingType.BOOL, default=False, label="Close the thread of the question before",
            description="When a new question is asked. The bot needs Manage Threads.",
        ),
        PluginSetting(
            "polls", SettingType.BOOL, default=True, label="Add a poll to questions with answers to choose from",
            description="Discord's own poll, which runs until the next question. A vote counts as an answer.",
        ),
        PluginSetting(
            "order", SettingType.SELECT, default="shuffle", label="Order of the questions",
            choices=(("shuffle", "Shuffled, each one once"), ("order", "In the order they were added")),
        ),
        PluginSetting(
            "at_end", SettingType.SELECT, default="again", label="When all questions were asked",
            choices=(("again", "Start again"), ("stop", "Stop until there are new ones")),
        ),
        PluginSetting(
            "low", SettingType.INT, default=5, min=0, max=100, label="Tell staff when so many questions are left",
            description="In the channel for staff. 0 turns it off.",
        ),
        PluginSetting(
            "suggestions", SettingType.SELECT, default="check", label="Questions by members",
            choices=(("check", "Staff check them first"), ("direct", "Are added right away"),
                     ("off", "Members cannot suggest any")),
        ),
        PluginSetting(
            "suggest_role_id", SettingType.ROLE, default=0, label="Who can suggest questions",
            description="Only members with this role. Without one, everybody who sees the channel for questions can.",
        ),
        PluginSetting(
            "pending", SettingType.INT, default=3, min=1, max=20, label="Waiting questions per member",
            description="How many of their questions can wait for staff at the same time.",
        ),
        PluginSetting(
            "cooldown", SettingType.INT, default=60, min=0, max=10080, label="Minutes between two suggestions",
        ),
        PluginSetting(
            "credit", SettingType.BOOL, default=True, label="Show who suggested a question",
        ),
        PluginSetting(
            "tell", SettingType.BOOL, default=True, label="Tell members what became of their question",
            description="With a direct message when staff approve or deny it.",
        ),
        PluginSetting(
            "staff_role_id", SettingType.ROLE, default=0, label="Staff role",
            description="May approve, edit and deny questions by members. People with Manage Server always may.",
        ),
        PluginSetting(
            "staff_channel_id", SettingType.CHANNEL, default=0, label="Channel for staff",
            description="A private channel for questions to check, and for warnings such as when a question could not "
                        "be posted.",
        ),
        PluginSetting(
            "streaks", SettingType.BOOL, default=True, label="Count who answers",
            description="The first message to a question counts, until the next one is asked. Whoever answers every "
                        "question has a streak.",
        ),
        PluginSetting(
            "milestones", SettingType.STRING, default="7, 30, 100", label="Milestones",
            description="Up to three. Whoever answers so many questions in a row is congratulated. Leave empty for "
                        "none.",
        ),
        PluginSetting("role_1_id", SettingType.ROLE, default=0, label="Role for the first milestone"),
        PluginSetting("role_2_id", SettingType.ROLE, default=0, label="Role for the second milestone"),
        PluginSetting("role_3_id", SettingType.ROLE, default=0, label="Role for the third milestone"),
        PluginSetting(
            "take_roles", SettingType.BOOL, default=False, label="Take these roles away when a streak ends",
        ),
        MEMORY,
    )

    async def setup(self):
        cog = None
        try:
            self.service = QotdService(self)
            await self.service.start()
            cog = QotdCog(self.service)
            await self.ctx.add_cog(cog)
            register(self, self.service)
            self.auto_setup = AutoSetup(self, QotdSetup(self))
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
