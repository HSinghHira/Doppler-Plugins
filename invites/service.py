"""Who invited whom, what counts, and role rewards. Events, commands and the dashboard all end up here."""

import asyncio
import functools
import time
from dataclasses import dataclass, field

import discord

from .errors import InviteTrackerError
from .links import Credit, Link, Links
from .messages import MAX_LENGTH, amount, plain, reward_message, span
from .store import STATUS, Store

VERIFIER_ID = "verifier"
DAY = 86400
MAX_DAYS = 365
MAX_REWARDS = 50
MAX_INVITES = 100_000
LOG_LINES = 15
RETRY_AFTER = 2
FILTERS = {
    "all": "1",
    "counted": f"{STATUS} = 'counted'",
    "waiting": f"{STATUS} = 'waiting'",
    "not": f"{STATUS} IN ('left', 'lost', 'young', 'returned', 'void')",
    "unknown": "inviter_id IS NULL",
}

# (attribute on discord.Permissions, name shown in Discord)
# Inviting a lot of people must never make somebody staff.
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


@dataclass(frozen=True)
class Config:
    stay: int  # in seconds, as is min_age
    min_age: int
    keep: bool
    highest_only: bool
    demote: bool
    who: str
    need_role_id: int
    announce_channel_id: int
    announce_message: str
    log_channel_id: int


@dataclass
class Tally:
    """What one member's invites came to."""

    bonus: int = 0
    statuses: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return max(0, self.statuses.get("counted", 0) + self.bonus)

    @property
    def waiting(self) -> int:
        return self.statuses.get("waiting", 0)

    @property
    def left(self) -> int:
        return self.statuses.get("left", 0) + self.statuses.get("lost", 0)

    @property
    def refused(self) -> int:
        return sum(self.statuses.get(status, 0) for status in ("young", "returned", "void"))

    def to_dict(self) -> dict:
        return {
            "invites": self.total, "bonus": self.bonus, "waiting": self.waiting, "left": self.left,
            "refused": self.refused,
        }


def has_role(member, role_id: int) -> bool:
    return any(role.id == role_id for role in member.roles)


def joined_at(member) -> int:
    return int(member.joined_at.timestamp()) if member.joined_at else 0


def account_age(member) -> int:
    """How old the account was when its owner joined, in seconds."""
    return max(0, joined_at(member) - int(member.created_at.timestamp()))


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise InviteTrackerError("Invite Tracker is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


class InviteService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.store = Store(plugin.ctx.db)
        self.links = Links()
        self.rewards: dict[int, int] = {}
        self.stopping = False
        self.failure: str | None = None  # Discord's last refusal, for the page.
        self._logged: str | None = None
        self._installed_at = 0
        self._saved_links: dict[str, Link] = {}
        self._arrived: dict[int, discord.Member] = {}
        self._missed_events = True  # After a start or a lost connection.
        self._look = asyncio.Event()
        self._pay = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self._track_lock, self._reward_lock = asyncio.Lock(), asyncio.Lock()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()

    async def start(self):
        await self.store.migrate()
        self._installed_at = await self.store.note("installed_at")
        if not self._installed_at:
            self._installed_at = int(time.time())
            await self.store.set_note("installed_at", self._installed_at)
        self.rewards = await self.store.rewards()
        self._saved_links = await self.store.links()
        if await self.store.note("links_known"):
            self.links.known = dict(self._saved_links)

    def start_tasks(self):
        # Apart, so that Discord's limits on giving roles never hold up the look at the links.
        self._tasks = [
            asyncio.create_task(self._repeat(self.track, self._look), name="invites-track"),
            asyncio.create_task(self._repeat(self.reward, self._pay), name="invites-reward"),
        ]

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        self._look.set()
        self._pay.set()
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while invites were still being handled.")
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _repeat(self, work, wake: asyncio.Event, interval: float = 60.0):
        """A background task. It must not hold up setup(), so it waits for the connection here."""
        await self.bot.wait_until_ready()
        while not self.stopping:
            wake.clear()
            try:
                await work()
            except InviteTrackerError as error:
                if self.stopping:
                    return
                self._note_failure(error.message)
            except Exception:
                self.log.exception("Looking after the invites failed. It will be tried again.")
            try:
                await asyncio.wait_for(wake.wait(), interval)
                # People who join together are handled together.
                await asyncio.sleep(1)
            except TimeoutError:
                pass

    def _note_failure(self, message: str):
        """Keep a problem for the page, and log it once rather than every minute."""
        self.failure = message
        if message != self._logged:
            self.log.warning("%s", message)
            self._logged = message

    # ------------------------------------------------------------------ setup

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while its members are not known yet."""
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        if guild is None or not guild.chunked or getattr(guild, "unavailable", False):
            return None
        return guild

    def _require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise InviteTrackerError("The bot is still connecting to Discord. Try again in a moment.", 503)
        return self.guild

    async def config(self) -> Config:
        values = await self.settings.all()

        def days(key: str) -> int:
            return max(0, min(MAX_DAYS, values[key])) * DAY

        return Config(
            stay=days("stay_days"), min_age=days("min_account_days"), keep=values["keep_leavers"],
            highest_only=values["stack"] == "highest", demote=values["demote"], who=values["who"],
            need_role_id=values["need_role_id"], announce_channel_id=values["announce_channel_id"],
            announce_message=values["announce_message"], log_channel_id=values["log_channel_id"],
        )

    def _hold_up(self, guild, config: Config) -> str | None:
        """Why nothing counts at the moment, or None."""
        if config.who == "role":
            role = guild.get_role(config.need_role_id) if config.need_role_id else None
            if role is None:
                return "Choose the role members need in the settings. Until then, no further invites count."
            if role.is_default():
                return "The role members need cannot be @everyone. Until you change it, no further invites count."
        # Installed rather than running: reloading Verifier must not let
        # everybody who is still unverified in.
        elif config.who != "always" and VERIFIER_ID in self.bot.plugins.manifests:
            return (
                "Verifier is installed, so nothing counts before you decide how to combine the two. In the settings, "
                "set \"Who counts\" to members with a role and choose Verifier's verified role."
            )
        return None

    @staticmethod
    def _takes_part(member, config: Config) -> bool:
        if member.bot or member.pending:
            return False
        return config.who != "role" or has_role(member, config.need_role_id)

    @staticmethod
    def role_problem(guild, role) -> str | None:
        """Why the bot cannot give this role, or None when it can."""
        if role is None:
            return "A reward's role no longer exists. Remove that reward."
        if role.is_default():
            return "@everyone cannot be a reward, because everybody already has it."
        if role.managed:
            return f"@{role.name} is managed by Discord or an integration, so it cannot be a reward."
        powers = [name for attribute, name in STAFF_PERMISSIONS if getattr(role.permissions, attribute)]
        if powers:
            return f"@{role.name} cannot be a reward because it has staff permissions: {', '.join(powers)}."
        if not guild.me.guild_permissions.manage_roles:
            return "The bot is missing the Manage Roles permission, so it cannot give rewards."
        if role >= guild.me.top_role:
            return f"Move the bot's own role above @{role.name} in Server Settings > Roles."
        return None

    @staticmethod
    def _channel(guild, channel_id: int, purpose: str) -> discord.TextChannel | None:
        """Where to post, or None if no channel is chosen."""
        if not channel_id:
            return None
        channel = guild.get_channel(channel_id)
        if channel is None:
            raise InviteTrackerError(f"The {purpose} no longer exists. Choose another one in the settings.")
        if not isinstance(channel, discord.TextChannel):
            raise InviteTrackerError(f"The {purpose} must be a normal text channel.")
        permissions = channel.permissions_for(guild.me)
        missing = [
            name for key, name in (("view_channel", "View Channel"), ("send_messages", "Send Messages"))
            if not getattr(permissions, key)
        ]
        if missing:
            raise InviteTrackerError(f"The bot cannot post in #{channel.name}: missing {', '.join(missing)}.")
        return channel

    def problems(self, guild, config: Config) -> list[str]:
        found = []
        if not guild.me.guild_permissions.manage_guild:
            found.append("The bot is missing the Manage Server permission, so it cannot see who invited new members.")
        found.append(self._hold_up(guild, config))
        found += [self.role_problem(guild, guild.get_role(role_id)) for role_id in self.rewards]
        for channel_id, purpose in (
            (config.announce_channel_id, "channel for rewards"), (config.log_channel_id, "log channel")
        ):
            try:
                self._channel(guild, channel_id, purpose)
            except InviteTrackerError as error:
                found.append(error.message)
        if config.announce_channel_id and not config.announce_message.strip():
            found.append("The reward message is empty, so rewards are not announced.")
        return list(dict.fromkeys(problem for problem in found if problem))

    # ----------------------------------------------------------------- events

    def arrived(self, member):
        self._arrived[member.id] = member
        self._look.set()

    @operation
    async def departed(self, member):
        # Discord took their roles. Should they come back, they get them again.
        await self.store.note_gone(member.id)
        self._look.set()

    def reconnected(self):
        self._missed_events = True
        self._look.set()

    def link_created(self, invite):
        self.links.created(self._link(invite, uses=0))

    def link_deleted(self, invite):
        self.links.deleted(invite.code, time.time())

    # ------------------------------------------------------------ who invited

    @staticmethod
    def _link(invite, uses: int | None = None) -> Link:
        inviter = invite.inviter
        return Link(
            code=invite.code, inviter_id=inviter.id if inviter and not inviter.bot else None,
            uses=(invite.uses or 0) if uses is None else uses, max_uses=invite.max_uses or 0,
            expires_at=int(invite.expires_at.timestamp()) if invite.expires_at else 0,
        )

    async def _current_links(self, guild) -> dict[str, Link] | None:
        """All links as they are now, or None if the bot may not see them."""
        if not guild.me.guild_permissions.manage_guild:
            return None
        try:
            invites = await guild.invites()
            if "VANITY_URL" in guild.features and (vanity := await guild.vanity_invite()):
                invites = [*invites, vanity]
        except discord.Forbidden:
            return None
        except discord.HTTPException as error:
            raise InviteTrackerError(
                f"Discord did not show the invite links (error {error.status}). It will be tried again."
            ) from error
        return {invite.code: self._link(invite) for invite in invites}

    async def _credit(self, guild, people: int, live: bool) -> Credit:
        links = await self._current_links(guild)
        if links is None:
            self.links.forget()
            return Credit()
        if self.links.known is None:
            self.links.known = links
            return Credit()
        if people and live and sum(self.links.used(links, people, time.time()).values()) < people:
            # Discord can be a moment behind with its counts.
            await asyncio.sleep(RETRY_AFTER)
            links = await self._current_links(guild) or links
        if not people and live:
            return Credit()
        return self.links.credit(links, people, time.time(), live)

    async def _save_links(self):
        known = self.links.known
        if (known or {}) != self._saved_links:
            await self.store.save_links(known or {}, self._saved_links)
            self._saved_links = dict(known or {})
        await self.store.set_note("links_known", int(known is not None))

    @operation
    async def track(self):
        """Note who joined with whose link and who left, also if that happened while the bot was away."""
        async with self._track_lock:
            await self._track()
        self._pay.set()

    async def _track(self):
        guild = self.guild
        if guild is None:
            return
        config, now = await self.config(), int(time.time())
        last_seen = await self.store.note("last_seen", now)
        times, after_gap = await self.store.times(), self._missed_events
        handled, new, live = dict(self._arrived), {}, not after_gap
        for member in [*handled.values(), *guild.members]:
            at, (known_at, left_at) = joined_at(member), times.get(member.id, (0, None))
            if member.bot or at < self._installed_at or member.id in new:
                continue
            if at != known_at:
                new[member.id] = member
                live = live and member.id in handled
            elif left_at is not None and guild.get_member(member.id) is not None:
                await self.store.still_here(member.id)
        if new or after_gap or self.links.known is None:
            credit = await self._credit(guild, len(new), live)
            self._missed_events = False
        lines = []
        for member in new.values():
            await self._note_join(member, credit, member.id not in times)
            times[member.id] = (joined_at(member), None)
        for user_id, member in handled.items():
            if self._arrived.get(user_id) is member:
                del self._arrived[user_id]
        await self._save_links()
        if new and config.log_channel_id:
            lines += await self._describe_joins(guild, config, new)
        for user_id, (at, left_at) in times.items():
            if left_at is None and guild.get_member(user_id) is None:
                # When is not known exactly, so take the last time they were surely here.
                await self.store.left(user_id, max(at, min(last_seen, now)))
                if config.log_channel_id:
                    lines += await self._describe_leaver(guild, config, user_id)
        await self.store.set_note("last_seen", now)
        await self._write_log(guild, config, lines)

    async def _note_join(self, member, credit: Credit, first_time: bool):
        inviter_id = credit.inviter_id if credit.inviter_id != member.id else None
        returned = first_time and bool(getattr(getattr(member, "flags", None), "did_rejoin", False))
        await self.store.joined(
            member.id, inviter_id, credit.code, joined_at(member), account_age(member), returned
        )

    # -------------------------------------------------------- counting, roles

    async def tallies(self, config: Config) -> dict[int, Tally]:
        found: dict[int, Tally] = {}
        for user_id, status, number in await self.store.statuses(config.keep, config.min_age):
            found.setdefault(user_id, Tally()).statuses[status] = number
        for user_id, bonus in (await self.store.bonuses()).items():
            found.setdefault(user_id, Tally()).bonus = bonus
        return found

    @operation
    async def reward(self):
        """Count everybody who has stayed long enough, and bring the reward roles up to date."""
        async with self._reward_lock:
            guild, config = self.guild, await self.config()
            if guild is None or self._hold_up(guild, config):
                return
            await self._count(guild, config)
            await self._sync_all(guild, config)

    async def _count(self, guild, config: Config):
        now, counted = int(time.time()), []
        for user_id, inviter_id, at in await self.store.ripe(now - config.stay, config.min_age):
            member = guild.get_member(user_id)
            if member is not None and joined_at(member) == at and self._takes_part(member, config):
                await self.store.count(user_id, now)
                counted.append((member, inviter_id))
        if counted and config.log_channel_id:
            tallies = await self.tallies(config)
            await self._write_log(guild, config, [
                f"✅ The invite of {plain(member.display_name)} counts now. {self._person(guild, inviter_id)} has "
                f"{amount(tallies[inviter_id].total, 'invite')}." for member, inviter_id in counted
            ])

    @staticmethod
    def _earned(rewards: dict[int, int], config: Config, invites: int, given: set[int]) -> set[int]:
        if not config.demote:
            # Whoever once got a reward counts as having its number of invites.
            invites = max(invites, *(rewards[role_id] for role_id in given if role_id in rewards), 0)
        reached = {role_id: needed for role_id, needed in rewards.items() if needed <= invites}
        if config.highest_only and reached:
            return {role_id for role_id, needed in reached.items() if needed == max(reached.values())}
        return set(reached)

    async def _sync_all(self, guild, config: Config):
        tallies, given, failure = await self.tallies(config), await self.store.given(), None
        for user_id in tallies.keys() | given.keys():
            if self.stopping:
                return
            member, had = guild.get_member(user_id), given.get(user_id, {})
            if member is None:
                if not all(had.values()):
                    await self.store.note_gone(user_id)
            elif self._takes_part(member, config):
                try:
                    await self._sync(member, tallies.get(user_id, Tally()).total, had, config)
                except discord.NotFound:
                    pass  # The member or the role is gone.
                except discord.HTTPException as error:
                    failure = f"Discord did not accept a role reward (error {error.status}, code {error.code})."
                    self._note_failure(failure)
                    if isinstance(error, discord.Forbidden):
                        return  # The next member would fail as well.
        if failure is None and self.failure and self.failure.startswith("Discord did not accept a role"):
            self.failure = self._logged = None

    async def _sync(self, member, invites: int, had: dict[int, bool], config: Config):
        """Give and take reward roles so that they fit the number of invites."""
        guild, rewards = member.guild, self.rewards  # Staff may change them meanwhile.
        given = {role_id for role_id, gone in had.items() if not gone}
        wanted, news = self._earned(rewards, config, invites, set(had)), []
        # Taking comes last, so that nobody is without a role in between.
        for role_id in sorted(wanted - given, key=rewards.get):  # What was given and is gone, staff took away.
            role = guild.get_role(role_id)
            if self.role_problem(guild, role):
                continue
            if not has_role(member, role_id):
                await member.add_roles(role, reason="Invite Tracker: reward")
                if role_id not in had:
                    news.append(role)
            await self.store.note_given(member.id, role_id)
        for role_id in sorted((given & set(rewards)) - wanted):
            role = guild.get_role(role_id)
            if role is not None and has_role(member, role_id):
                if self.role_problem(guild, role):
                    continue
                await member.remove_roles(role, reason="Invite Tracker: not enough invites")
            await self.store.note_taken(member.id, role_id)
        if news:
            await self._announce(member, news[-1], invites, config)

    async def _announce(self, member, role, invites: int, config: Config):
        if config.announce_message.strip():
            await self._post(
                member.guild, config.announce_channel_id, "channel for rewards",
                **reward_message(config.announce_message, member, role, invites),
            )

    async def _post(self, guild, channel_id: int, purpose: str, **message):
        try:
            channel = self._channel(guild, channel_id, purpose)
            if channel is not None:
                await channel.send(**message)
        except InviteTrackerError as error:
            self._note_failure(error.message)
        except discord.HTTPException as error:
            self._note_failure(
                f"Discord did not accept a message in the {purpose} (error {error.status}, code {error.code})."
            )

    # -------------------------------------------------------------- staff log

    @staticmethod
    def _person(guild, user_id: int) -> str:
        member = guild.get_member(user_id)
        return f"**{plain(member.display_name)}**" if member else f"<@{user_id}>"

    async def _write_log(self, guild, config: Config, lines: list[str]):
        if not lines:
            return
        rest = len(lines) - LOG_LINES
        text = "\n".join(line[:MAX_LENGTH // (LOG_LINES + 1)] for line in lines[:LOG_LINES])
        if rest > 0:
            text += f"\nAnd {rest} more. The dashboard shows all of them."
        await self._post(
            guild, config.log_channel_id, "log channel", content=text,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def _describe_joins(self, guild, config: Config, members: dict) -> list[str]:
        lines = []
        for user_id, member in list(members.items())[:LOG_LINES]:
            row = await self._row(config, user_id)
            who = f"📥 {member.mention} ({plain(member.display_name)}) joined"
            if row["inviter_id"] is None:
                lines.append(f"{who}. It is not known who invited them.")
                continue
            line = f"{who}, invited by {self._person(guild, row['inviter_id'])}."
            if row["status"] != "waiting" or config.stay:
                line += f" {self._explain(guild, config, row)}."
            lines.append(line)
        return lines + ["…"] * (len(members) - len(lines))

    async def _describe_leaver(self, guild, config: Config, user_id: int) -> list[str]:
        row = await self._row(config, user_id)
        if row["inviter_id"] is None:
            return []
        effect = {"left": "so the invite does not count", "lost": "so the invite is lost",
                  "counted": "and the invite still counts"}.get(row["status"], "and the invite never counted")
        stayed = span(row["left_at"] - row["joined_at"])
        return [f"📤 <@{user_id}> left after {stayed}, {effect}. Invited by {self._person(guild, row['inviter_id'])}."]

    async def _row(self, config: Config, user_id: int) -> dict:
        _, rows = await self.store.joins(config.keep, config.min_age, "user_id = ?3", user_id)
        if not rows:
            raise InviteTrackerError("Nothing is known about how this member joined.", 404)
        return rows[0]

    def _explain(self, guild, config: Config, row: dict) -> str:
        """What a join is worth and why, without a full stop."""
        status = row["status"]
        if status == "waiting":
            left = row["joined_at"] + config.stay - int(time.time())
            if left > 0:
                left += DAY - 1 if left > DAY else 3599 if left > 3600 else 59  # Rounded up, to promise nothing.
                return f"Counts in {span(left)}"
            member = guild.get_member(row["user_id"])
            if self._hold_up(guild, config):
                return "Stayed long enough, but nothing counts at the moment"
            if member is not None and member.pending:
                return "Has to accept the server's rules first"
            if member is not None and not self._takes_part(member, config):
                return f"Needs the {guild.get_role(config.need_role_id).name} role first"
            return "Counts in a moment"
        stayed = span((row["left_at"] or row["joined_at"]) - row["joined_at"])
        return {
            "counted": "Counts" if row["left_at"] is None else f"Counts, left after {stayed}",
            "lost": f"Counted, but left after {stayed}",
            "left": f"Left after {stayed}",
            "young": f"Does not count: the account was {span(row['account_age'])} old",
            "returned": "Does not count: was on the server before",
            "void": "Does not count: staff decided so",
            "reset": "From before the invites were reset",
            "unknown": "It is not known who invited them",
        }[status]

    # --------------------------------------------------- commands and the page

    @operation
    async def overview(self) -> dict:
        config, guild = await self.config(), self.guild
        return {
            "connected": guild is not None, "problems": self.problems(guild, config) if guild else [],
            "failure": self.failure, "stay_days": config.stay // DAY, "rewards": len(self.rewards),
        }

    async def _ranking(self, guild, config: Config) -> list[tuple[int, object, Tally]]:
        """Rank, member and invites of everybody who is still here, best first."""
        people = [
            (member, tally) for user_id, tally in (await self.tallies(config)).items()
            if (member := guild.get_member(user_id)) is not None and not member.bot
            and (tally.bonus or tally.statuses.keys() - {"reset"})
        ]
        people.sort(key=lambda entry: (-entry[1].total, -entry[1].waiting, entry[0].id))
        return [(rank, *entry) for rank, entry in enumerate(people, start=1)]

    @staticmethod
    def _entry(rank: int | None, member, tally: Tally) -> dict:
        return {
            "id": str(member.id), "name": member.display_name, "username": member.name, "rank": rank,
            **tally.to_dict(),
        }

    @operation
    async def leaderboard(self, offset: int = 0, limit: int = 10, search: str = "") -> dict:
        guild = self._require_guild()
        people = await self._ranking(guild, await self.config())
        if search:
            seen, wanted = {member.id for _, member, _ in people}, search.casefold()
            # Also who has no invites yet, so that staff can give them some.
            people += [
                (None, member, Tally())
                for member in sorted(guild.members, key=lambda member: member.display_name.casefold())
                if not member.bot and member.id not in seen
            ]
            people = [
                entry for entry in people
                if wanted in entry[1].display_name.casefold() or wanted in entry[1].name.casefold()
            ]
        return {"total": len(people), "members": [self._entry(*entry) for entry in people[offset:offset + limit]]}

    @operation
    async def standing(self, member) -> dict:
        """One member's invites and the next reward."""
        if member.bot:
            raise InviteTrackerError("Bots do not invite people.")
        config, guild = await self.config(), self._require_guild()
        people = await self._ranking(guild, config)
        rank, _, tally = next((entry for entry in people if entry[1].id == member.id), (None, member, Tally()))
        ahead = [(needed, role_id) for role_id, needed in self.rewards.items()
                 if needed > tally.total and guild.get_role(role_id)]
        return {**self._entry(rank, member, tally), "next": min(ahead, default=None), "stay_days": config.stay // DAY}

    def _named(self, guild, user_id: int) -> dict:
        member = guild.get_member(user_id)
        return {
            "id": str(user_id), "present": member is not None,
            "name": member.display_name if member else f"Member {user_id}", "username": member.name if member else "",
        }

    def _shown(self, guild, config: Config, row: dict) -> dict:
        inviter_id = row["inviter_id"]
        return {
            **self._named(guild, row["user_id"]), "code": row["code"], "joined_at": row["joined_at"],
            "status": row["status"], "explanation": self._explain(guild, config, row),
            "inviter": self._named(guild, inviter_id) if inviter_id else None,
        }

    @operation
    async def joins(self, inviter_id: int = 0, show: str = "all", offset: int = 0, limit: int = 25) -> dict:
        guild, config = self._require_guild(), await self.config()
        where = f"{FILTERS[show]} AND (?3 = 0 OR inviter_id = ?3)"
        total, rows = await self.store.joins(config.keep, config.min_age, where, inviter_id, offset, limit)
        return {
            "total": total, "joins": [self._shown(guild, config, row) for row in rows],
            "inviter": self._named(guild, inviter_id) if inviter_id else None,
        }

    @operation
    async def who_invited(self, member) -> dict:
        guild, config = self._require_guild(), await self.config()
        return self._shown(guild, config, await self._row(config, member.id))

    def member(self, member_id: int):
        member = self._require_guild().get_member(member_id)
        if member is None:
            raise InviteTrackerError("That member is no longer here.", 404)
        return member

    @operation
    async def change_bonus(self, member, number: int, add: bool) -> dict:
        if member.bot:
            raise InviteTrackerError("Bots do not invite people.")
        if add:
            await self.store.add_bonus(member.id, number, MAX_INVITES)
        else:
            await self.store.set_bonus(member.id, number)
        self._pay.set()
        return await self.standing(member)

    @operation
    async def assign(self, member, inviter):
        """Set who invited a member, for joins that could not be told."""
        if member.bot or inviter.bot:
            raise InviteTrackerError("Bots cannot invite people or be invited.")
        if member.id == inviter.id:
            raise InviteTrackerError("Nobody can invite themselves.")
        await self.store.assign(member.id, inviter.id, joined_at(member), account_age(member))
        self._pay.set()
        return await self.who_invited(member)

    @operation
    async def set_void(self, user_id: int, void: bool):
        config = await self.config()
        if (await self._row(config, user_id))["inviter_id"] is None:
            raise InviteTrackerError("It is not known who invited this member, so there is nothing to change.")
        await self.store.set_void(user_id, void)
        self._pay.set()

    @operation
    async def start_over(self):
        await self.store.start_over()
        self._pay.set()

    @operation
    async def set_reward(self, role, invites: int):
        guild = self._require_guild()
        if role is None:
            raise InviteTrackerError("That role does not exist.", 404)
        problem = self.role_problem(guild, role)
        # Its place in the list or a missing permission can still be put right later.
        if problem and "cannot be a reward" in problem:
            raise InviteTrackerError(problem)
        if role.id == (await self.config()).need_role_id:
            raise InviteTrackerError(f"Members already need @{role.name} to take part, so it cannot be a reward.")
        if role.id not in self.rewards and len(self.rewards) >= MAX_REWARDS:
            raise InviteTrackerError(f"There can be up to {MAX_REWARDS} role rewards.")
        await self.store.set_reward(role.id, invites)
        self.rewards = await self.store.rewards()
        self._pay.set()

    @operation
    async def remove_reward(self, role_id: int):
        if role_id not in self.rewards:
            raise InviteTrackerError("That role is not a reward.", 404)
        await self.store.remove_reward(role_id)
        self.rewards = await self.store.rewards()

    def settings_changed(self):
        self._pay.set()
