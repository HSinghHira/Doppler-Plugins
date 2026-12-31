"""Who gets which roles, and when. Events, commands and the background task all end up here."""

import asyncio
import functools
from dataclasses import dataclass
from weakref import WeakValueDictionary

import discord

from .store import Store

VERIFIER_ID = "verifier"

# (attribute on discord.Permissions, name shown in Discord)
# A role that everyone gets without anybody looking must not carry these.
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


class AutoRoleError(Exception):
    """An expected failure. The message is shown to whoever asked."""

    def __init__(self, message: str, refused: bool = False):
        super().__init__(message)
        self.message = message
        # Discord refused it, so trying the next member would fail as well.
        self.refused = refused


@dataclass(frozen=True)
class Config:
    when: str  # "join", "role" or "always"
    wait_role_id: int
    member_role_ids: tuple[int, ...]
    bot_role_ids: tuple[int, ...]

    def role_ids(self, member) -> tuple[int, ...]:
        return self.bot_role_ids if member.bot else self.member_role_ids


def has_role(member, role_id: int) -> bool:
    return any(role.id == role_id for role in member.roles)


def joined_at(member) -> int:
    return int(member.joined_at.timestamp()) if member.joined_at else 0


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise AutoRoleError("Auto Role is restarting. Try again in a moment.")
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


class AutoRoleService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.store = Store(plugin.ctx.db)
        self.stopping = False
        self.installed_at = 0
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._locks: WeakValueDictionary = WeakValueDictionary()
        self._logged: list[str] = []
        self._give_all: asyncio.Task | None = None
        self.progress = {"running": False, "total": 0, "done": 0, "failed": 0, "error": None}

    async def start(self):
        await self.store.migrate()
        self.installed_at = await self.store.installed_at()

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while roles were still being given.")
        if self._give_all is not None:
            self._give_all.cancel()
            await asyncio.gather(self._give_all, return_exceptions=True)

    def _lock(self, user_id: int) -> asyncio.Lock:
        return self._locks.setdefault(user_id, asyncio.Lock())

    # ------------------------------------------------------------------ setup

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while its members are not known yet."""
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        return guild if guild is not None and guild.chunked else None

    def _require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise AutoRoleError("The bot is still connecting to Discord. Try again in a moment.")
        return self.guild

    async def config(self) -> Config:
        values = await self.settings.all()
        chosen = [values["role_1_id"], values["role_2_id"], values["role_3_id"]]
        return Config(
            when=values["give_when"],
            wait_role_id=values["wait_role_id"],
            member_role_ids=tuple(dict.fromkeys(role_id for role_id in chosen if role_id)),
            bot_role_ids=(values["bot_role_id"],) if values["bot_role_id"] else (),
        )

    @property
    def _verifier_installed(self) -> bool:
        # Installed rather than running: turning Verifier off for a moment, or
        # reloading it, must not let everybody who is still unverified in.
        return VERIFIER_ID in self.bot.plugins.manifests

    def _hold_up(self, guild, config: Config) -> str | None:
        """Why no member can get roles at the moment, or None."""
        if config.when == "role":
            role = guild.get_role(config.wait_role_id) if config.wait_role_id else None
            if role is None:
                return "Choose the role to wait for in the settings. Until then, members get nothing."
            if role.is_default():
                return "The role to wait for cannot be @everyone. Until you change it, members get nothing."
            if role.id in config.member_role_ids:
                return f"@{role.name} is both the role to wait for and a role to give. Choose different ones."
        elif config.when != "always" and self._verifier_installed:
            return (
                "Verifier is installed, so members get nothing before you decide how to combine the two. In the "
                "settings, set \"Give roles\" to wait for Verifier's verified role, or to not wait for verification."
            )
        return None

    @staticmethod
    def _role_problem(guild, role_id: int) -> str | None:
        """Why a role cannot be given, or None when it can."""
        role = guild.get_role(role_id)
        if role is None:
            return "A chosen role no longer exists. Choose another one or none."
        if role.is_default():
            return "@everyone cannot be given, because everybody already has it."
        if role.managed:
            return f"@{role.name} is managed by Discord or an integration, so it cannot be given."
        powers = [name for attribute, name in STAFF_PERMISSIONS if getattr(role.permissions, attribute)]
        if powers:
            return f"@{role.name} is not given because it has staff permissions: {', '.join(powers)}."
        if not guild.me.guild_permissions.manage_roles:
            return "The bot is missing the Manage Roles permission."
        if role >= guild.me.top_role:
            return f"Move the bot's own role above @{role.name} in Server Settings > Roles."
        return None

    def _problems(self, guild, config: Config) -> list[str]:
        found = [self._role_problem(guild, role_id) for role_id in config.member_role_ids + config.bot_role_ids]
        if config.member_role_ids:
            found.insert(0, self._hold_up(guild, config))
        return list(dict.fromkeys(problem for problem in found if problem))

    # ----------------------------------------------------------------- giving

    def _roles_for(self, member, config: Config) -> list[discord.Role]:
        """The roles this member may have now. Empty while they have to wait."""
        if not member.bot:
            # Giving a role to somebody who has not accepted the server's rules
            # would let them skip those rules.
            if member.pending or self._hold_up(member.guild, config):
                return []
            if config.when == "role" and not has_role(member, config.wait_role_id):
                return []
        return [
            member.guild.get_role(role_id) for role_id in config.role_ids(member)
            if self._role_problem(member.guild, role_id) is None
        ]

    async def _give(self, member, again: bool, reason: str):
        """Give what is missing, and note it.

        Unless `again` is set, a role that was given before is left alone, so
        that staff can take it away.
        """
        config = await self.config()
        newcomer = await self.store.get(member.id)
        given = newcomer["given"] if newcomer else []
        for role in self._roles_for(member, config):
            if role.id in given and not again:
                continue
            if not has_role(member, role.id):
                await self._add_role(member, role, reason)
            if role.id not in given:
                given.append(role.id)
                if newcomer:
                    await self.store.update(member.id, given, False)
        wanted = config.role_ids(member)
        if newcomer and wanted and set(wanted) <= set(given):
            await self.store.update(member.id, given, True)

    @staticmethod
    async def _add_role(member, role, reason: str):
        try:
            await member.add_roles(role, reason=reason)
        except discord.Forbidden as error:
            raise AutoRoleError(
                f"Discord did not allow me to give @{role.name}. I need the Manage Roles permission, and my own "
                "role must be above it.", refused=True
            ) from error
        except discord.NotFound as error:
            raise AutoRoleError(f"The member or @{role.name} is gone.") from error
        except discord.HTTPException as error:
            raise AutoRoleError(f"Discord could not give @{role.name} right now.") from error

    async def _settle(self, member):
        """Give a newcomer their roles if it is time. Whoever is left over is tried again later."""
        newcomer = await self.store.get(member.id)
        if newcomer is not None and not newcomer["done"]:
            await self._give(member, again=False, reason="Auto Role")

    # ----------------------------------------------------------------- events

    @operation
    async def joined(self, member):
        async with self._lock(member.id):
            await self.store.start(member.id, joined_at(member))
            await self._settle(member)

    @operation
    async def left(self, member):
        async with self._lock(member.id):
            await self.store.forget(member.id)

    @operation
    async def updated(self, before, after):
        config = await self.config()
        got_role = (
            config.when == "role"
            and not has_role(before, config.wait_role_id)
            and has_role(after, config.wait_role_id)
        )
        accepted_rules = before.pending and not after.pending
        if not got_role and not accepted_rules:
            return
        async with self._lock(after.id):
            if got_role or await self.store.get(after.id) is None:
                await self.store.start(after.id, joined_at(after))
            await self._settle(after)

    # ------------------------------------------------------------- background

    @operation
    async def catch_up(self):
        """Handle who came or left while the bot was away, and whoever could not get their roles yet."""
        guild = self.guild
        if guild is None:
            return
        self._log_problems(self._problems(guild, await self.config()))
        known = await self.store.all()
        for member in list(guild.members):
            if self.stopping:
                return
            newcomer = known.get(member.id)
            missed = joined_at(member) >= self.installed_at if newcomer is None else (
                newcomer["joined_at"] != joined_at(member)
            )
            if not missed and (newcomer is None or newcomer["done"]):
                continue
            async with self._lock(member.id):
                if guild.get_member(member.id) is None:
                    continue
                if missed:
                    current = await self.store.get(member.id)
                    if current is None or current["joined_at"] != joined_at(member):
                        await self.store.start(member.id, joined_at(member))
                try:
                    await self._settle(member)
                except AutoRoleError as error:
                    self.log.warning("Member %s did not get their roles yet: %s", member.id, error.message)
                    if error.refused:
                        return
        for user_id in known:
            async with self._lock(user_id):
                if guild.get_member(user_id) is None:
                    await self.store.forget(user_id)

    def _log_problems(self, problems: list[str]):
        if problems != self._logged:
            for problem in problems:
                self.log.warning("%s", problem)
            self._logged = problems

    async def run(self, interval: float = 60.0):
        """The background task. It must not hold up setup(), so it waits here."""
        await self.bot.wait_until_ready()
        while not self.stopping:
            try:
                await self.catch_up()
            except AutoRoleError:
                return  # The plugin is stopping.
            except Exception:
                self.log.exception("Catching up with new members failed. It will be tried again.")
            await asyncio.sleep(interval)

    # --------------------------------------------------------------- commands

    @operation
    async def status(self) -> str:
        guild = self._require_guild()
        config = await self.config()

        def names(role_ids) -> str:
            return ", ".join(f"<@&{role_id}>" for role_id in role_ids if guild.get_role(role_id)) or "none"

        when = {
            "role": f"once they have <@&{config.wait_role_id}>" if config.wait_role_id else "after another role",
            "always": "when they join, without waiting for verification",
        }.get(config.when, "when they join")
        lines = [
            f"**Members get:** {names(config.member_role_ids)}",
            f"**When:** {when}",
            f"**Bots get:** {names(config.bot_role_ids)}",
        ]
        if config.member_role_ids or config.bot_role_ids:
            lines.append(f"**Newcomers still waiting for roles:** {await self.store.waiting()}")
        else:
            lines.append("⚠️ Nothing is given yet. Choose a role in Auto Role's settings on the dashboard.")
        lines += [f"⚠️ {problem}" for problem in self._problems(guild, config)]

        progress = self.progress
        if progress["running"] or progress["total"]:
            state = "in progress" if progress["running"] else "stopped" if progress["error"] else "finished"
            lines.append(f"**Give to everyone:** {state}, {progress['done']} of {progress['total']} members done")
            if progress["failed"]:
                lines.append(f"⚠️ {progress['failed']} members could not be given their roles.")
            if progress["error"]:
                lines.append(f"⚠️ {progress['error']}")
        return "\n".join(lines)

    def _lacking(self, guild, config: Config) -> list[discord.Member]:
        return [
            member for member in guild.members
            if member.id != guild.me.id
            and any(not has_role(member, role.id) for role in self._roles_for(member, config))
        ]

    @operation
    async def give_all(self, actor: str, confirmed: bool) -> str:
        """Give the roles to people who were here first. Runs in the background, as Discord limits how fast it goes."""
        guild = self._require_guild()
        config = await self.config()
        if self.progress["running"]:
            raise AutoRoleError("This is already running. `/autorole status` shows how far it is.")
        if not config.member_role_ids and not config.bot_role_ids:
            raise AutoRoleError("Choose a role in Auto Role's settings on the dashboard first.")
        members = self._lacking(guild, config)
        problems = "".join(f"\n⚠️ {problem}" for problem in self._problems(guild, config))
        if not members:
            return f"Nobody is missing a role that they may have now.{problems}"
        count = f"{len(members)} {'member' if len(members) == 1 else 'members'}"
        if not confirmed:
            return (
                f"This gives roles to {count}. Auto Role cannot take them back. "
                f"To go ahead, run the command again with `confirm` set to True.{problems}"
            )
        # Nothing is awaited since the check above, so two of these cannot start.
        self.progress = {"running": True, "total": len(members), "done": 0, "failed": 0, "error": None}
        self._give_all = asyncio.create_task(
            self._run_give_all(members, f"Auto Role, asked by {actor}"[:400]), name="autorole-give-all"
        )
        return f"✅ Giving roles to {count}. `/autorole status` shows how far it is.{problems}"

    async def _run_give_all(self, members, reason: str):
        progress = self.progress
        try:
            for member in members:
                try:
                    await self._give_one(member, reason)
                    progress["done"] += 1
                except AutoRoleError as error:
                    if self.stopping:
                        return
                    progress["failed"] += 1
                    if error.refused:
                        progress["error"] = error.message
                        return
        except Exception:
            self.log.exception("Giving roles to everyone failed.")
            progress["error"] = "Something went wrong. The details are in the bot's log."
        finally:
            progress["running"] = False

    @operation
    async def _give_one(self, member, reason: str):
        async with self._lock(member.id):
            await self._give(member, again=True, reason=reason)
