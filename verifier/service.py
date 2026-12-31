"""Everything that can happen to a member who has to verify, whoever asked for it.

Buttons, slash commands, Discord events and dashboard endpoints all end up
here, so the rules are written once.
"""

import asyncio
import functools
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from weakref import WeakValueDictionary

import discord

from .challenge import MAX_ATTEMPTS, Challenge, ImageChallenge, account_reasons, describe
from .errors import VerifierError
from .panel import DEFAULT_PANEL, panel_embed, validate_panel
from .server_setup import ServerSetup
from .store import VerifierStore, now

WEEK = 7 * 24 * 3600
RUSH_WINDOW = 60  # joins are counted over this many seconds
RUSH_COOLDOWN = 600  # a rush ends when no new one was noticed for this long
KICK_GRACE = 3600  # nobody is kicked this soon after a start, as they may have found the bot offline
MAX_REASON = 200
LISTED_CHANNELS = 5

# (attribute on discord.Permissions, name shown in Discord)
POST_PERMISSIONS = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("embed_links", "Embed Links"),
)
# A role that everyone can get by pressing a button must not carry these.
STAFF_PERMISSIONS = (
    ("administrator", "Administrator"),
    ("manage_guild", "Manage Server"),
    ("manage_roles", "Manage Roles"),
    ("manage_channels", "Manage Channels"),
    ("manage_messages", "Manage Messages"),
    ("manage_webhooks", "Manage Webhooks"),
    ("kick_members", "Kick Members"),
    ("ban_members", "Ban Members"),
    ("moderate_members", "Timeout Members"),
)
NO_MENTIONS = discord.AllowedMentions.none()


@dataclass(frozen=True)
class Actor:
    """Who did something. Endpoints are not told which operator is signed in."""

    id: int | None
    name: str

    @classmethod
    def of(cls, user) -> "Actor":
        return cls(user.id, user.display_name[:100])


DASHBOARD = Actor(None, "Dashboard")
AUTOMATIC = Actor(None, "Verifier")
IN_DISCORD = Actor(None, "Someone in Discord")


def missing_permissions(channel, who, wanted) -> list[str]:
    granted = channel.permissions_for(who)
    return [name for attribute, name in wanted if not getattr(granted, attribute)]


def has_role(member, role_id: int) -> bool:
    return any(role.id == role_id for role in member.roles)


def joined_at(member) -> int:
    return int(member.joined_at.timestamp()) if member.joined_at else now()


@contextmanager
def explain(action: str, permission: str):
    """Turn Discord's refusals into something a person can act on."""
    try:
        yield
    except discord.Forbidden as error:
        raise VerifierError(
            f"Discord did not allow me to {action}. I need the {permission} permission, and my highest role "
            "must be above the member's roles and the verified role.", 409
        ) from error
    except discord.NotFound as error:
        raise VerifierError(f"I could not {action} because the member or role is gone.", 404) from error
    except discord.HTTPException as error:
        raise VerifierError(f"Discord could not {action} right now. Try again in a moment.", 502) from error


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise VerifierError("Verifier is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


class VerifierService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.store = VerifierStore(plugin.ctx.db)
        # Builds the buttons under a message; set by the plugin so that this
        # module does not depend on the views, which depend on it.
        self.make_panel_view = None
        self.make_review_view = None
        self.stopping = False
        self.installed_at = 0
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._locks: WeakValueDictionary = WeakValueDictionary()
        self._panel_lock = asyncio.Lock()
        self._joins: deque[tuple[float, int]] = deque()
        self._rush_until = 0.0
        self._backfill: asyncio.Task | None = None
        self.backfill = {"running": False, "total": 0, "done": 0, "failed": 0, "error": None}
        self.setup = ServerSetup(self)

    async def start(self):
        await self.store.migrate()
        self.installed_at = await self.store.installed_at()

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a verification was still running.")
        if self._backfill is not None:
            self._backfill.cancel()
            await asyncio.gather(self._backfill, return_exceptions=True)
        await self.setup.stop()

    @operation
    async def guarded(self, action, *args):
        """Run one step of a longer job, which teardown waits for like any other action."""
        return await action(*args)

    def _lock(self, user_id: int) -> asyncio.Lock:
        return self._locks.setdefault(user_id, asyncio.Lock())

    # ---------------------------------------------------------------- lookups

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while it is not connected."""
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _require_guild(self) -> discord.Guild:
        guild = self.guild
        if guild is None:
            raise VerifierError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return guild

    async def config(self) -> dict:
        """Settings with out-of-range numbers brought back into range."""
        values = await self.settings.all()
        return {
            "verified_role_id": values["verified_role_id"],
            "review_channel_id": values["review_channel_id"],
            "reviewer_role_id": values["reviewer_role_id"],
            "check": values["check"] if values["check"] in ("button", "image") else "emoji",
            "min_account_days": min(max(values["min_account_days"], 0), 3650),
            "hold_without_avatar": values["hold_without_avatar"],
            "rush_joins": max(values["rush_joins"], 0),
            "kick_after_hours": max(values["kick_after_hours"], 0),
        }

    async def is_reviewer(self, member) -> bool:
        if member.guild_permissions.administrator:
            return True
        role_id = (await self.config())["reviewer_role_id"]
        # @everyone has the server's own id; choosing it must not make everyone staff.
        return bool(role_id) and role_id != member.guild.id and has_role(member, role_id)

    def _role_problem(self, guild, role_id: int) -> str | None:
        """Why the verified role cannot be given, or None when it can."""
        if not role_id:
            return "Choose a verified role in the settings."
        role = guild.get_role(role_id)
        if role is None:
            return "The verified role no longer exists."
        if role.is_default() or role.managed:
            return f"The verified role cannot be {'@everyone' if role.is_default() else 'managed by an integration'}."
        powers = [name for attribute, name in STAFF_PERMISSIONS if getattr(role.permissions, attribute)]
        if powers:
            return f"@{role.name} would give every member these permissions: {', '.join(powers)}. Remove them first."
        if not guild.me.guild_permissions.manage_roles:
            return "The bot is missing the Manage Roles permission."
        if role >= guild.me.top_role:
            return f"Move the bot's own role above @{role.name} in Server Settings > Roles."
        return None

    async def _verified_role(self, guild) -> discord.Role:
        role_id = (await self.config())["verified_role_id"]
        problem = self._role_problem(guild, role_id)
        if problem:
            raise VerifierError(problem, 409)
        return guild.get_role(role_id)

    async def _find_member(self, guild, user_id: int) -> discord.Member | None:
        member = guild.get_member(user_id)
        if member is not None:
            return member
        try:
            return await guild.fetch_member(user_id)
        except discord.NotFound:
            return None
        except discord.HTTPException as error:
            raise VerifierError("Discord could not look up this member. Try again in a moment.", 502) from error

    async def _get(self, user_id: int) -> dict:
        record = await self.store.get(user_id)
        if record is None:
            raise VerifierError("Verifier does not know that member.", 404)
        return record

    # ---------------------------------------------------------------- joining

    @operation
    async def joined(self, member):
        rush, started = await self._note_join(member)
        async with self._lock(member.id):
            await self._register(member, rush)
        if started:
            await self.store.mark_rush([user_id for _, user_id in self._joins])
            await self._announce_rush(member.guild, len(self._joins))

    async def _note_join(self, member) -> tuple[bool, bool]:
        """Whether members are rushing in, and whether that was only noticed now."""
        limit = (await self.config())["rush_joins"]
        moment = time.monotonic()
        if not limit:
            self._joins.clear()
            self._rush_until = 0.0
            return False, False
        self._joins.append((moment, member.id))
        while self._joins[0][0] < moment - RUSH_WINDOW:
            self._joins.popleft()
        was_rushing = moment < self._rush_until
        if len(self._joins) >= limit:
            self._rush_until = moment + RUSH_COOLDOWN
        rushing = moment < self._rush_until
        return rushing, rushing and not was_rushing

    @property
    def rushing(self) -> bool:
        return time.monotonic() < self._rush_until

    async def _register(self, member, rush: bool = False) -> dict:
        """Start a record for somebody who has just joined, minding how an earlier stay ended."""
        reasons = []
        earlier = await self.store.get(member.id)
        if earlier is not None:
            if earlier["status"] == "rejected" or "rejected" in earlier["reasons"]:
                reasons.append("rejected")
            elif earlier["reasons"]:
                reasons.append("returned")
        if rush:
            reasons.append("rush")
        actor = Actor.of(member)
        await self.store.start(actor.id, actor.name, joined_at(member), reasons)
        await self.store.add_event(actor.id, "joined", actor.id, actor.name)
        return await self.store.get(member.id)

    async def _announce_rush(self, guild, count: int):
        channel = guild.get_channel((await self.config())["review_channel_id"])
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            await channel.send(
                f"⚠️ {count} members joined within a minute. New members are held for review until this calms down.",
                allowed_mentions=NO_MENTIONS,
            )
        except discord.HTTPException as error:
            self.log.warning("Could not announce a join rush in the review channel: %s", error)

    @operation
    async def left(self, member):
        async with self._lock(member.id):
            await self._mark_left(member.id)

    async def _mark_left(self, user_id: int):
        record = await self.store.get(user_id)
        # A rejected or expired member also "leaves" when they are kicked.
        if record is None or record["status"] not in ("waiting", "held", "verified"):
            return
        await self.store.set_status(user_id, "left")
        await self.store.add_event(user_id, "left", user_id, record["name"])
        await self._close_review(record, "Left the server")

    @operation
    async def roles_changed(self, before, after):
        """Somebody gave or took the verified role by hand."""
        role_id = (await self.config())["verified_role_id"]
        had, has = has_role(before, role_id), has_role(after, role_id)
        if had == has:
            return
        async with self._lock(after.id):
            record = await self.store.get(after.id)
            if record is None:
                return
            if has and record["status"] != "verified":
                await self._mark_verified(record, IN_DISCORD)
            # Deleting the role takes it from everyone, which says nothing about them.
            elif had and record["status"] == "verified" and after.guild.get_role(role_id):
                await self.store.set_status(after.id, "waiting", ["role_removed"])
                await self.store.add_event(after.id, "role_removed", None, IN_DISCORD.name)

    # -------------------------------------------------------------- verifying

    @operation
    async def begin(self, member) -> Challenge | ImageChallenge | str:
        """Answer the panel's button: a challenge to solve, or what happened instead."""
        async with self._lock(member.id):
            role, record = await self._ready_to_verify(member)
            if isinstance(record, str):
                return record
            check = (await self.config())["check"]
            if check == "button":
                return await self._decide(member, role, record)
            return ImageChallenge() if check == "image" else Challenge()

    @operation
    async def ask_staff(self, member) -> str:
        """Not everybody can read a picture, so staff may decide instead."""
        async with self._lock(member.id):
            _, record = await self._ready_to_verify(member)
            if isinstance(record, str):
                return record
            return await self._hold(member, [*record["reasons"], "asked"])

    async def _ready_to_verify(self, member):
        role_id = (await self.config())["verified_role_id"]
        if role_id and has_role(member, role_id):
            record = await self.store.get(member.id)
            if record is not None and record["status"] != "verified":
                await self._mark_verified(record, IN_DISCORD)
            return None, "✅ You are already verified."
        try:
            role = await self._verified_role(member.guild)
        except VerifierError as error:
            self.log.warning("A member could not verify: %s", error.message)
            raise VerifierError(
                "Verification is not set up correctly yet. Please tell an administrator.", 409
            ) from None
        if member.pending:
            raise VerifierError("Accept the server's rules in Discord first, then press the button again.", 409)

        record = await self.store.get(member.id)
        if record is None or record["status"] in ("rejected", "expired", "left"):
            record = await self._register(member)  # They joined while the bot was away.
        if record["status"] == "held":
            return role, "🕵️ Staff still have to look at your account. You get access as soon as they approve it."
        return role, record

    @operation
    async def answer(self, member, passed: bool) -> str:
        """The end of a challenge. Returns what to tell the member."""
        async with self._lock(member.id):
            role, record = await self._ready_to_verify(member)
            if isinstance(record, str):
                return record
            if passed:
                return await self._decide(member, role, record)
            attempts = record["attempts"] + 1
            await self.store.set_attempts(member.id, attempts)
            if attempts >= MAX_ATTEMPTS:
                return await self._hold(member, [*record["reasons"], "failed"])
            left = MAX_ATTEMPTS - attempts
            return (
                "❌ That was not right. Press the button on the panel to try again. "
                f"You have {left} {'try' if left == 1 else 'tries'} left."
            )

    async def _decide(self, member, role, record: dict) -> str:
        config = await self.config()
        reasons = record["reasons"] + account_reasons(
            member, config["min_account_days"], config["hold_without_avatar"]
        )
        if reasons:
            return await self._hold(member, reasons)
        await self._give_role(member, role, "Passed the verification")
        await self._mark_verified(record, AUTOMATIC)
        return "✅ You are verified. Welcome!"

    async def _give_role(self, member, role, reason: str):
        with explain("give the verified role", "Manage Roles"):
            await member.add_roles(role, reason=reason)

    async def _mark_verified(self, record: dict, actor: Actor):
        user_id = record["user_id"]
        await self.store.set_status(user_id, "verified", [])
        await self.store.add_event(user_id, "verified", actor.id, actor.name)
        await self._close_review(record, f"Approved by {actor.name}")

    # -------------------------------------------------------------- reviewing

    async def _hold(self, member, reasons: list[str]) -> str:
        reasons = list(dict.fromkeys(reasons))
        await self.store.set_status(member.id, "held", reasons)
        await self.store.add_event(member.id, "held", None, AUTOMATIC.name, ". ".join(describe(reasons)))
        await self._post_review(member, reasons)
        return "🕵️ Thanks! Staff will take a quick look at your account, and you get access once they approve it."

    async def _post_review(self, member, reasons: list[str]):
        channel_id = (await self.config())["review_channel_id"]
        if not channel_id:
            return  # The dashboard lists them as well.
        channel = member.guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            self.log.warning("The review channel is missing or is not a text channel.")
            return
        embed = discord.Embed(
            title="Member waiting for approval",
            description=f"{member.mention} ({discord.utils.escape_markdown(member.display_name)})",
            colour=discord.Colour.orange(),
        )
        embed.add_field(name="Why", value="\n".join(f"• {text}" for text in describe(reasons)), inline=False)
        embed.add_field(name="Account created", value=f"<t:{int(member.created_at.timestamp())}:R>")
        embed.add_field(name="User ID", value=str(member.id))
        view = self.make_review_view()
        try:
            message = await channel.send(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
            await self.store.set_review(member.id, channel.id, message.id)
        except discord.HTTPException as error:
            self.log.warning("Could not post in the review channel: %s", error)
        finally:
            # Sending registers this view for the message. The persistent one
            # answers instead, and is the only one Doppler removes on unload.
            view.stop()

    async def _close_review(self, record: dict, outcome: str):
        """Take the buttons off a review message once there is nothing left to decide."""
        if not record["review_message_id"]:
            return
        await self.store.set_review(record["user_id"], None, None)
        guild = self.guild
        channel = guild.get_channel(record["review_channel_id"]) if guild else None
        if channel is None:
            return
        embed = discord.Embed(
            title="Review finished",
            description=f"<@{record['user_id']}> ({discord.utils.escape_markdown(record['name'])})",
            colour=discord.Colour.dark_grey(),
        )
        embed.add_field(name="Outcome", value=discord.utils.escape_markdown(outcome)[:1024])
        try:
            await channel.get_partial_message(record["review_message_id"]).edit(embed=embed, view=None)
        except discord.HTTPException as error:
            self.log.warning("Could not update a message in the review channel: %s", error)

    async def _require_reviewer(self, member):
        if not await self.is_reviewer(member):
            raise VerifierError("Only review staff and administrators can do that.", 403)

    @operation
    async def reviewed_member(self, staff, message_id: int) -> int:
        """Whom a review message is about, if this person may decide on it."""
        await self._require_reviewer(staff)
        record = await self.store.by_review(message_id)
        if record is None:
            raise VerifierError("This review is already finished.", 409)
        return record["user_id"]

    @operation
    async def approve_as(self, staff, user_id: int):
        await self._require_reviewer(staff)
        await self._approve(user_id, Actor.of(staff))

    @operation
    async def approve(self, user_id: int, actor: Actor):
        await self._approve(user_id, actor)

    async def _approve(self, user_id: int, actor: Actor):
        guild = self._require_guild()
        async with self._lock(user_id):
            role = await self._verified_role(guild)
            member = await self._present_member(guild, user_id)
            if member.bot:
                raise VerifierError("Bots do not have to verify.")
            record = await self.store.get(user_id)
            if record is not None and record["status"] == "verified" and has_role(member, role.id):
                raise VerifierError("This member is already verified.", 409)
            await self._give_role(member, role, f"Approved by {actor.name}")
            if record is None:
                record = await self._register(member)
            await self._mark_verified(record, actor)

    async def _present_member(self, guild, user_id: int) -> discord.Member:
        member = await self._find_member(guild, user_id)
        if member is None:
            await self._mark_left(user_id)
            raise VerifierError("This member is no longer in the server.", 409)
        return member

    @operation
    async def reject_as(self, staff, user_id: int):
        await self._require_reviewer(staff)
        await self._reject(user_id, Actor.of(staff), "")

    @operation
    async def reject(self, user_id: int, actor: Actor, reason: str = ""):
        await self._reject(user_id, actor, reason)

    async def _reject(self, user_id: int, actor: Actor, reason: str):
        """Kick somebody who is waiting. Members who are already in are out of reach here."""
        guild = self._require_guild()
        async with self._lock(user_id):
            record = await self._get(user_id)
            if record["status"] not in ("waiting", "held"):
                raise VerifierError("Only members who are still waiting can be rejected.", 409)
            member = await self._present_member(guild, user_id)
            with explain("kick this member", "Kick Members"):
                await member.kick(reason=f"Rejected by {actor.name}{': ' + reason if reason else ''}")
            await self.store.set_status(user_id, "rejected")
            await self.store.add_event(user_id, "rejected", actor.id, actor.name, reason)
            await self._close_review(record, f"Rejected by {actor.name}")

    # ------------------------------------------------------- existing members

    async def _existing(self, guild, role_id: int) -> list[discord.Member]:
        """Members without the role who were here first, or who verified before the role was changed."""
        records = await self.store.all()

        def eligible(member) -> bool:
            if member.bot or member.pending or has_role(member, role_id):
                return False
            record = records.get(member.id)
            if record is not None and record["status"] in ("held", "verified"):
                return record["status"] == "verified"
            if record is not None and "role_removed" in record["reasons"]:
                return False
            return member.joined_at is not None and joined_at(member) < self.installed_at

        return [member for member in guild.members if eligible(member)]

    @operation
    async def start_backfill(self) -> dict:
        """Give the role to existing members in the background, as Discord limits how fast that goes."""
        guild = self._require_guild()
        if self.backfill["running"] or self.setup.running:
            raise VerifierError("Verifier is already changing the server. Wait until it is done.", 409)
        # Set before anything is awaited, so that a second press cannot start another.
        self.backfill = {"running": True, "total": 0, "done": 0, "failed": 0, "error": None}
        try:
            role = await self._verified_role(guild)
            members = await self._existing(guild, role.id)
        except BaseException:
            self.backfill["running"] = False
            raise
        self.backfill["total"] = len(members)
        self._backfill = asyncio.create_task(self._run_backfill(members, role), name="verifier-backfill")
        return self.backfill

    async def _run_backfill(self, members, role):
        progress = self.backfill
        try:
            for member in members:
                try:
                    await self._backfill_one(member, role)
                    progress["done"] += 1
                except VerifierError as error:
                    if self.stopping:
                        return
                    if error.status == 409:  # Missing permissions would fail for everyone.
                        progress["error"] = error.message
                        return
                    progress["failed"] += 1
        except Exception:
            self.log.exception("Giving the role to existing members failed.")
            progress["error"] = "Something went wrong. The details are in the bot's log."
        finally:
            progress["running"] = False

    @operation
    async def _backfill_one(self, member, role):
        async with self._lock(member.id):
            await self._give_role(member, role, "Was a member before verification was turned on")
            record = await self.store.get(member.id)
            if record is not None and record["status"] != "verified":
                await self._mark_verified(record, DASHBOARD)

    # ----------------------------------------------------------- housekeeping

    @operation
    async def reconcile(self):
        """Catch up with who came, left or got the role while the bot was away."""
        guild = self.guild
        if guild is None or not guild.chunked:
            return
        role_id = (await self.config())["verified_role_id"]
        for member in list(guild.members):
            if member.bot or self.stopping:
                continue
            async with self._lock(member.id):
                record = await self.store.get(member.id)
                if record is None or record["status"] in ("rejected", "expired", "left"):
                    if not has_role(member, role_id) and joined_at(member) >= self.installed_at:
                        await self._register(member)
                elif record["status"] in ("waiting", "held") and has_role(member, role_id):
                    await self._mark_verified(record, IN_DISCORD)
        for user_id, record in (await self.store.all()).items():
            if record["status"] in ("waiting", "held", "verified") and guild.get_member(user_id) is None:
                async with self._lock(user_id):
                    await self._mark_left(user_id)

    @operation
    async def kick_overdue(self):
        """Remove those who never verified, but only while verifying is possible."""
        guild, config = self.guild, await self.config()
        hours = config["kick_after_hours"]
        if not hours or guild is None or not guild.me.guild_permissions.kick_members:
            return
        if self._role_problem(guild, config["verified_role_id"]) or not (await self.store.panel())["message_id"]:
            return
        for overdue in await self.store.overdue(self.installed_at, now() - hours * 3600):
            if self.stopping:
                return
            user_id = overdue["user_id"]
            async with self._lock(user_id):
                record = await self._get(user_id)
                member = guild.get_member(user_id)
                if record["status"] != "waiting" or member is None or member.guild_permissions.administrator:
                    continue
                if has_role(member, config["verified_role_id"]):
                    await self._mark_verified(record, IN_DISCORD)
                    continue
                try:
                    with explain("kick a member who did not verify", "Kick Members"):
                        await member.kick(reason=f"Did not verify within {hours} hours")
                except VerifierError as error:
                    self.log.warning("Could not kick member %s: %s", user_id, error.message)
                    continue
                await self.store.set_status(user_id, "expired")
                await self.store.add_event(
                    user_id, "expired", None, AUTOMATIC.name, f"Did not verify within {hours} hours"
                )

    async def run(self, interval: float = 300.0):
        """The background task. It must not hold up setup(), so it waits here."""
        await self.bot.wait_until_ready()
        started, first = time.monotonic(), True
        while not self.stopping:
            try:
                if first:
                    await self.reconcile()
                    first = False
                if time.monotonic() - started >= KICK_GRACE:
                    await self.kick_overdue()
            except VerifierError:
                if self.stopping:
                    return
                self.log.warning("Verifier housekeeping was interrupted. It will run again.")
            except Exception:
                self.log.exception("Verifier housekeeping failed. It will run again.")
            await asyncio.sleep(interval)

    # ------------------------------------------------------------------ panel

    @operation
    async def panel(self) -> dict:
        stored = await self.store.panel()
        stored["draft"] = stored["draft"] or DEFAULT_PANEL
        return stored

    @operation
    async def save_panel(self, raw):
        await self.store.save_draft(validate_panel(raw))

    @operation
    async def publish(self, channel, raw=None, always_new: bool = False) -> dict:
        return await self.post_panel(channel, raw, always_new)

    async def post_panel(self, channel, raw=None, always_new: bool = False) -> dict:
        """Post the panel in a channel, or update the one that is already there."""
        if not isinstance(channel, discord.TextChannel):
            raise VerifierError("The panel can only be posted in a text channel.")
        missing = missing_permissions(channel, channel.guild.me, POST_PERMISSIONS)
        if missing:
            raise VerifierError(f"In #{channel.name} I am missing: {', '.join(missing)}.", 409)

        async with self._panel_lock:
            stored = await self.store.panel()
            panel = validate_panel(raw) if raw is not None else stored["draft"] or DEFAULT_PANEL
            await self.store.save_draft(panel)

            old_message = None
            if stored["message_id"]:
                old_channel = channel.guild.get_channel(stored["channel_id"])
                if old_channel is not None:
                    old_message = old_channel.get_partial_message(stored["message_id"])

            view = self.make_panel_view(panel)
            message, updated = None, False
            try:
                if old_message is not None and old_message.channel.id == channel.id and not always_new:
                    try:
                        await old_message.edit(embed=panel_embed(panel), view=view)
                        message, updated = old_message, True
                    except discord.NotFound:
                        old_message = None  # Deleted by hand, so post it again.
                if message is None:
                    message = await channel.send(embed=panel_embed(panel), view=view, allowed_mentions=NO_MENTIONS)
            except discord.Forbidden as error:
                raise VerifierError(
                    "Discord did not allow me to post the panel. Check my View Channel, Send Messages and "
                    "Embed Links permissions there.", 409
                ) from error
            except discord.HTTPException as error:
                raise VerifierError(
                    "Discord could not post the panel right now. Try again in a moment.", 502
                ) from error
            finally:
                view.stop()  # See _post_review.

            await self.store.save_published(panel, channel.id, message.id)

            warning = None
            if old_message is not None and not updated:
                try:
                    await old_message.delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException as error:
                    self.log.warning("Could not delete the previous verification panel: %s", error)
                    warning = "The previous panel could not be deleted. Delete it by hand; its button still works."
            return {"updated": updated, "message_id": message.id, "warning": warning}

    # --------------------------------------------------------------- overview

    @operation
    async def overview(self) -> dict:
        guild = self.guild
        role_id = (await self.config())["verified_role_id"]
        role = guild.get_role(role_id) if guild and role_id else None
        return {
            "connected": guild is not None,
            "counts": await self.store.counts(now() - WEEK),
            "rush": self.rushing,
            "problems": await self._problems(),
            "existing": {
                "role": role.name if role else None,
                "count": len(await self._existing(guild, role_id)) if role else 0,
                "progress": self.backfill,
            },
            "setup": {"progress": self.setup.progress, "undo": await self.setup.undo_plan()},
        }

    @operation
    async def plan_setup(self, keep: list[int] | None) -> dict:
        return await self.setup.plan(keep)

    @operation
    async def start_setup(self, keep: list[int], shown: str) -> dict:
        return await self.setup.start(keep, shown)

    @operation
    async def undo_setup(self, delete: bool) -> dict:
        return await self.setup.start_undo(delete)

    @operation
    async def problems(self) -> list[dict]:
        return await self._problems()

    async def _problems(self) -> list[dict]:
        """What is missing before verification works, most important first."""
        guild = self.guild
        if guild is None:
            return [{"level": "error", "text": "The bot is not connected to Discord yet."}]
        config = await self.config()
        problems = []

        def add(level: str, text: str):
            problems.append({"level": level, "text": text})

        role_problem = self._role_problem(guild, config["verified_role_id"])
        if role_problem:
            add("error", role_problem)

        panel = await self.store.panel()
        panel_channel = guild.get_channel(panel["channel_id"]) if panel["channel_id"] else None
        if not panel["message_id"]:
            add("error", "No panel is published yet, so members cannot verify.")
        elif panel_channel is None:
            add("error", "The panel's channel no longer exists. Publish the panel again.")
        else:
            missing = missing_permissions(panel_channel, guild.default_role, (
                ("view_channel", "View Channel"), ("read_message_history", "Read Message History"),
            ))
            if missing:
                add("error", f"New members cannot see the panel. In #{panel_channel.name}, give @everyone: "
                             f"{', '.join(missing)}.")

        review = guild.get_channel(config["review_channel_id"])
        if not config["review_channel_id"]:
            add("warning", "No review channel is set, so held members only appear on this dashboard page.")
        elif not isinstance(review, discord.TextChannel):
            add("error", "The review channel no longer exists or is not a normal text channel.")
        else:
            missing = missing_permissions(review, guild.me, POST_PERMISSIONS)
            if missing:
                add("error", f"In #{review.name} the bot is missing: {', '.join(missing)}.")

        if not guild.me.guild_permissions.kick_members:
            if config["kick_after_hours"]:
                add("error", "The bot is missing the Kick Members permission, so nobody is removed for not verifying.")
            else:
                add("warning", "The bot is missing the Kick Members permission, so Reject does not work.")

        if not role_problem:
            role = guild.get_role(config["verified_role_id"])
            others = [
                channel for _, channels in guild.by_category() for channel in channels
                if panel_channel is None or channel.id != panel_channel.id
            ]
            # Channels the operator chose to keep open during setup need no reminder.
            chosen = {c["channel_id"] for c in await self.store.changes() if c["kind"] == "overwrite" and c["after"]}
            visible = [
                f"#{c.name}" for c in others
                if c.id not in chosen and c.permissions_for(guild.default_role).view_channel
            ]
            if visible:
                names = ", ".join(visible[:LISTED_CHANNELS])
                more = f" and {len(visible) - LISTED_CHANNELS} more" if len(visible) > LISTED_CHANNELS else ""
                add("warning", f"Unverified members can see {names}{more}. Hide them with the server setup below, or "
                               f"deny View Channel to @everyone and allow it for @{role.name} yourself.")
            if others and not any(c.permissions_for(role).view_channel for c in others):
                add("warning", f"@{role.name} does not open any channel. Allow it View Channel where verified "
                               "members belong.")
        return problems

    @operation
    async def options(self) -> list[dict]:
        """Text channels the panel can go to, in the order Discord shows them."""
        guild = self._require_guild()
        return [
            {
                "id": str(channel.id),
                "name": channel.name,
                "category": channel.category.name if channel.category else "",
                "usable": not missing_permissions(channel, guild.me, POST_PERMISSIONS),
            }
            for _, channels in guild.by_category()
            for channel in channels
            if isinstance(channel, discord.TextChannel)
        ]

    @operation
    async def search(self, status: str, text: str, limit: int, offset: int):
        return await self.store.search(status, text, limit, offset)

    @operation
    async def details(self, user_id: int) -> tuple[dict, list[dict]]:
        return await self._get(user_id), await self.store.events(user_id)
