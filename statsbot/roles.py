"""Roles that members get for being active, or for being quiet."""

import asyncio

import discord

from .errors import StatsBotError

MAX_RULES = 20
MAX_DAYS = 90      # As long as the numbers are kept at least.
MAX_AMOUNT = 1_000_000
KINDS = ("messages", "voice", "quiet")

# (attribute on discord.Permissions, name shown in Discord)
# Being active must never make somebody staff.
STAFF_PERMISSIONS = (
    ("administrator", "Administrator"),
    ("manage_guild", "Manage Server"),
    ("manage_roles", "Manage Roles"),
    ("manage_channels", "Manage Channels"),
    ("manage_messages", "Manage Messages"),
    ("manage_threads", "Manage Threads"),
    ("manage_webhooks", "Manage Webhooks"),
    ("manage_nicknames", "Manage Nicknames"),
    ("manage_expressions", "Manage Expressions"),
    ("manage_events", "Manage Events"),
    ("kick_members", "Kick Members"),
    ("ban_members", "Ban Members"),
    ("moderate_members", "Timeout Members"),
    ("move_members", "Move Members"),
    ("mute_members", "Mute Members"),
    ("deafen_members", "Deafen Members"),
    ("view_audit_log", "View Audit Log"),
    ("mention_everyone", "Mention Everyone"),
)


def powers(role) -> list[str]:
    return [name for attribute, name in STAFF_PERMISSIONS if getattr(role.permissions, attribute)]


def role_problem(guild, role) -> str | None:
    """Why the bot cannot give this role, or None when it can."""
    if role is None:
        return "The role of an activity rule no longer exists. Remove that rule."
    if role.is_default():
        return "@everyone cannot be given, because everybody already has it."
    if role.managed:
        return f"@{role.name} is managed by Discord or an integration, so it cannot be given."
    if strong := powers(role):
        return f"@{role.name} cannot be given because it has staff permissions: {', '.join(strong)}."
    if not guild.me.guild_permissions.manage_roles:
        return "The bot is missing the Manage Roles permission, so it cannot give activity roles."
    if role >= guild.me.top_role:
        return f"Move the bot's own role above @{role.name} in Server Settings > Roles."
    return None


class ActivityRoles:
    def __init__(self, service):
        self.service, self.store, self.log = service, service.store, service.log
        self.rules: dict[int, dict] = {}
        self.failure: str | None = None     # Discord's last refusal, for the page.
        self._again = False
        self._task: asyncio.Task | None = None

    async def start(self):
        self.rules = await self.store.rules()

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def begin(self):
        """Look at everybody's roles in the background, as Discord may slow this down."""
        if self.service.stopping or self.service.guild is None or not self.rules:
            return
        if self.running:
            self._again = True
            return
        self._task = asyncio.create_task(self._run(), name="statsbot-roles")

    async def _run(self):
        while True:
            self._again = False
            try:
                await self.sync()
            except discord.HTTPException as error:
                self.failure = f"Discord did not accept an activity role (error {error.status}, code {error.code})."
                self.log.warning("%s", self.failure)
            except Exception:
                self.log.exception("Updating the activity roles failed.")
                self.failure = "The activity roles could not be updated. The details are in the bot's log."
            if not self._again:
                return

    def problems(self, guild) -> list[str]:
        if not self.rules:
            return []
        found = [role_problem(guild, guild.get_role(role_id)) for role_id in self.rules]
        need = self.service.config.need_role_id
        if self.service.verifier_waits():
            found.append(
                "Verifier is installed, so no activity roles are given before you choose its verified role as the "
                "\"Role they need\" in the settings. Otherwise somebody could get a role before being verified.")
        elif need and guild.get_role(need) is None:
            found.append("The role that members need for activity roles no longer exists, so nobody gets one.")
        return [problem for problem in (*found, self.failure) if problem]

    # ------------------------------------------------------------------ rules

    async def set_rule(self, guild, role_id: int, kind: str, amount: int, days: int):
        role = guild.get_role(role_id)
        if role is None:
            raise StatsBotError("That role does not exist.", 404)
        if role_id == self.service.config.need_role_id:
            raise StatsBotError("Members already need this role to get activity roles.")
        problem = role_problem(guild, role)
        # Its place in the list or a missing permission can still be put right later.
        if problem and "cannot be given" in problem:
            raise StatsBotError(problem)
        if role_id not in self.rules and len(self.rules) >= MAX_RULES:
            raise StatsBotError(f"There can be up to {MAX_RULES} activity roles.")
        await self.store.set_rule(role_id, kind, amount, days)
        self.rules = await self.store.rules()
        self.failure = None
        self.begin()

    async def remove_rule(self, role_id: int):
        if role_id not in self.rules:
            raise StatsBotError("That role is not on the list.", 404)
        await self.store.remove_rule(role_id)
        self.rules = await self.store.rules()

    # ----------------------------------------------------------------- giving

    async def _deserved(self, guild, rule: dict) -> set[int] | None:
        """Who should have the role, or None while that cannot be said."""
        today, days = self.service.today(), rule["days"]
        if rule["kind"] == "quiet":
            if self.service.first_day + days > today:
                return None
            quiet = self.service.figures.quiet_members(guild, days, await self.store.last_days())
            return {member.id for member in quiet}
        index = 0 if rule["kind"] == "messages" else 1
        enough = rule["amount"] * (60 if index else 1)
        people = await self.store.people(today - days + 1, today)
        return {user_id for user_id, numbers in people.items() if numbers[index] >= enough}

    async def sync(self):
        """Give and take the roles so that they fit what members did."""
        guild, need = self.service.guild, self.service.config.need_role_id
        if guild is None or self.service.verifier_waits():
            return
        await self.service.flush()
        for role_id, rule in list(self.rules.items()):
            role = guild.get_role(role_id)
            if role_problem(guild, role):
                continue
            deserved = await self._deserved(guild, rule)
            if deserved is None:
                continue
            given = await self.store.given(role_id)
            members = {member.id: member for member in guild.members if not member.bot}
            wanted = {
                user_id for user_id in deserved
                if user_id in members and not members[user_id].pending and not self.service.left_out(members[user_id])
                and (not need or any(other.id == need for other in members[user_id].roles))
            }
            # What was given before and is gone, staff took away. It is not given again before it was lost for good.
            for user_id in sorted(wanted - given):
                member = members[user_id]
                if self.rules.get(role_id) != rule:
                    break       # Changed or removed meanwhile.
                if role not in member.roles:    # Who got it from staff keeps it whatever happens.
                    await self._change(member.add_roles, role, "StatsBot: activity")
                    await self.store.note_given(user_id, role_id)
            for user_id in sorted(given - wanted):
                member = members.get(user_id)
                if self.rules.get(role_id) != rule:
                    break
                if member is not None and role in member.roles:
                    await self._change(member.remove_roles, role, "StatsBot: activity no longer fits")
                await self.store.note_taken(user_id, role_id)
        self.failure = None

    @staticmethod
    async def _change(action, role, reason: str):
        try:
            await action(role, reason=reason)
        except discord.NotFound:
            pass    # The member or the role is gone.
