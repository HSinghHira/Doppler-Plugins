"""XP, levels and role rewards. Events, commands and the dashboard all end up here."""

import asyncio
import functools
import io
import random
import time
from weakref import WeakValueDictionary

import discord

from . import curve
from .cards import Cards
from .errors import LevelsError
from .messages import MAX_LENGTH, compose, fill_in, values
from .store import Store

VERIFIER_ID = "verifier"
MAX_REWARDS = 50
MAX_EXCLUDED = 100

# (attribute on discord.Permissions, name shown in Discord)
# Chatting a lot must never make somebody staff.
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


def has_role(member, role_id: int) -> bool:
    return any(role.id == role_id for role in member.roles)


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise LevelsError("Levels is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


class LevelsService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.store = Store(plugin.ctx.db)
        self.cards = Cards(self.store, plugin.ctx.data_dir, plugin.log)
        self.stopping = False
        self.failure: str | None = None  # Discord's last refusal, for the page.
        self._logged: str | None = None
        self.rewards: dict[int, int] = {}
        self.excluded: dict[int, str] = {}
        self.boards: set = set()  # Leaderboards in Discord whose buttons still work.
        self.progress = {"running": False, "total": 0, "done": 0, "error": None}
        self._apply_task: asyncio.Task | None = None
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._locks: WeakValueDictionary = WeakValueDictionary()

    async def start(self):
        await self.store.migrate()
        self.rewards = await self.store.rewards()
        self.excluded = await self.store.excluded()

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        for board in list(self.boards):
            board.stop()
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a level-up was still being handled.")
        if self._apply_task is not None:
            self._apply_task.cancel()
            await asyncio.gather(self._apply_task, return_exceptions=True)

    def _lock(self, user_id: int) -> asyncio.Lock:
        return self._locks.setdefault(user_id, asyncio.Lock())

    def _note_failure(self, message: str):
        """Keep a problem for the page, and log it once rather than for every message."""
        self.failure = message
        if message != self._logged:
            self.log.warning("%s", message)
            self._logged = message

    # ------------------------------------------------------------------ setup

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while its members are not known yet."""
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        return guild if guild is not None and guild.chunked else None

    def _require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise LevelsError("The bot is still connecting to Discord. Try again in a moment.", 503)
        return self.guild

    @staticmethod
    def _need_problem(guild, config: dict) -> str | None:
        """Why nobody can take part, or None."""
        if config["who"] != "role":
            return None
        role = guild.get_role(config["need_role_id"]) if config["need_role_id"] else None
        if role is None:
            return "Choose the role members need to take part in the settings. Until then, nobody earns XP."
        if role.is_default():
            return "The role members need cannot be @everyone. Until you change it, nobody earns XP."
        return None

    def _rewards_wait(self, config: dict) -> bool:
        # Installed rather than running: reloading Verifier must not let
        # everybody who is still unverified in.
        return config["who"] == "everyone" and VERIFIER_ID in self.bot.plugins.manifests

    def _takes_part(self, member, config: dict) -> bool:
        if member.bot or member.pending or self._need_problem(member.guild, config):
            return False
        return config["who"] != "role" or has_role(member, config["need_role_id"])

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

    def _announce_channel(self, guild, config: dict) -> discord.TextChannel:
        channel = guild.get_channel(config["announce_channel_id"]) if config["announce_channel_id"] else None
        if channel is None:
            raise LevelsError("Choose the level-up channel in the settings. Until then, level-ups are not announced.")
        if not isinstance(channel, discord.TextChannel):
            raise LevelsError("The level-up channel must be a normal text channel.")
        return channel

    @staticmethod
    def _check_sending(guild, channel):
        permissions = channel.permissions_for(guild.me)
        talk = ("send_messages_in_threads", "Send Messages in Threads")
        if not isinstance(channel, discord.Thread):
            talk = ("send_messages", "Send Messages")
        missing = [name for key, name in (("view_channel", "View Channel"), talk) if not getattr(permissions, key)]
        if missing:
            raise LevelsError(f"Level-ups cannot be announced in #{channel.name}: missing {', '.join(missing)}.")

    def problems(self, guild, config: dict) -> list[str]:
        found = [self._need_problem(guild, config)]
        if self.rewards:
            if self._rewards_wait(config):
                found.append(
                    "Verifier is installed, so no role rewards are given before you decide how to combine the two. "
                    "In the settings, set \"Who takes part\" to members with a role and choose Verifier's verified "
                    "role."
                )
            found += [self.role_problem(guild, guild.get_role(role_id)) for role_id in self.rewards]
        if config["announce"] != "off":
            if not config["announce_message"].strip():
                found.append("The level-up message is empty, so level-ups are not announced.")
            elif len(config["announce_message"]) > MAX_LENGTH:
                found.append(f"The level-up message is longer than {MAX_LENGTH} characters. The rest is cut off.")
        if config["announce"] == "channel":
            try:
                channel = self._announce_channel(guild, config)
                self._check_sending(guild, channel)
                if config["announce_style"] == "image" and not channel.permissions_for(guild.me).attach_files:
                    found.append(f"Without Attach Files in #{channel.name}, level-ups are announced without an image.")
            except LevelsError as error:
                found.append(error.message)
        return list(dict.fromkeys(problem for problem in found if problem))

    # --------------------------------------------------------------- standing

    async def _present(self, guild) -> list[tuple[int, object, dict]]:
        """Rank, member and numbers of everybody who is still here, best first."""
        rows = [(guild.get_member(row["user_id"]), row) for row in await self.store.all()]
        return [
            (rank, member, row)
            for rank, (member, row) in enumerate(((m, r) for m, r in rows if m is not None and not m.bot), start=1)
        ]

    async def _standing(self, member) -> dict:
        """What is known about one member, also when they never wrote anything."""
        people = await self._present(member.guild)
        for rank, other, row in people:
            if other.id == member.id:
                return {**row, "rank": rank}
        return {**await self.store.get(member.id), "rank": len(people) + 1}

    # ---------------------------------------------------------------- rewards

    def _earned(self, config: dict, xp: int, given: set[int]) -> set[int]:
        level = curve.level_at(xp)
        if not config["demote"]:
            # Whoever once got a reward counts as being at its level.
            level = max(level, *(self.rewards[role_id] for role_id in given if role_id in self.rewards), 0)
        reached = {role_id: at for role_id, at in self.rewards.items() if at <= level}
        if config["stack"] == "highest" and reached:
            return {role_id for role_id, at in reached.items() if at == max(reached.values())}
        return set(reached)

    async def _sync(self, member, xp: int, config: dict):
        """Give and take reward roles so that they fit the member's XP."""
        if not self.rewards or self._rewards_wait(config) or not self._takes_part(member, config):
            return
        guild = member.guild
        given = await self.store.given(member.id)
        wanted = self._earned(config, xp, given)
        try:
            # Taking comes last, so that nobody is without a role in between.
            for role_id in sorted(wanted - given):  # What was given before and is gone, staff took away.
                role = guild.get_role(role_id)
                if self.role_problem(guild, role):
                    continue
                if not has_role(member, role_id):
                    await member.add_roles(role, reason="Levels: reward")
                await self.store.note_given(member.id, role_id)
            for role_id in sorted((given & set(self.rewards)) - wanted):
                role = guild.get_role(role_id)
                if role is not None and has_role(member, role_id):
                    if self.role_problem(guild, role):
                        continue
                    await member.remove_roles(role, reason="Levels: reward no longer fits the level")
                await self.store.note_taken(member.id, role_id)
        except discord.NotFound:
            pass  # The member or the role is gone.
        except discord.HTTPException as error:
            raise LevelsError(f"Discord did not accept a role reward (error {error.status}, code {error.code}).") \
                from error

    async def _sync_quietly(self, member, xp: int, config: dict):
        try:
            await self._sync(member, xp, config)
        except LevelsError as error:
            self._note_failure(error.message)

    async def _apply(self, guild):
        try:
            config = await self.settings.all()
            people = await self._present(guild)
            self.progress["total"] = len(people)
            for _, member, _ in people:
                async with self._lock(member.id):
                    await self._sync(member, (await self.store.get(member.id))["xp"], config)
                self.progress["done"] += 1
        except LevelsError as error:
            self.progress["error"] = error.message
        except Exception:
            self.log.exception("Updating everybody's role rewards failed.")
            self.progress["error"] = "Something went wrong. The details are in the bot's log."
        finally:
            self.progress["running"] = False

    @operation
    async def apply_to_all(self):
        guild = self._require_guild()
        if self.progress["running"]:
            raise LevelsError("The role rewards are already being updated.", 409)
        self.progress = {"running": True, "total": 0, "done": 0, "error": None}
        self._apply_task = asyncio.create_task(self._apply(guild), name="levels-apply")

    # ----------------------------------------------------------------- events

    def _place_excluded(self, channel) -> bool:
        """Whether a channel, the channel of a thread, or their category earns no XP."""
        parent = getattr(channel, "parent", None) or channel
        places = (channel.id, parent.id, getattr(parent, "category_id", None))
        return any(self.excluded.get(place) == "channel" for place in places)

    @operation
    async def chatted(self, message):
        member, channel = message.author, message.channel
        if self._place_excluded(channel) or any(self.excluded.get(role.id) == "role" for role in member.roles):
            return
        config = await self.settings.all()
        if not self._takes_part(member, config):
            return
        now = int(time.time())
        async with self._lock(member.id):
            before = await self.store.get(member.id)
            if 0 <= now - before["earned_at"] < curve.SECONDS_BETWEEN:
                await self.store.count_message(member.id, before["xp"], before["earned_at"])
                return
            amount = round(random.randint(*curve.XP_PER_MESSAGE) * float(config["xp_rate"]))  # noqa: S311
            xp = min(curve.MAX_XP, before["xp"] + amount)
            await self.store.count_message(member.id, xp, now)
            await self._sync_quietly(member, xp, config)
        if curve.level_at(xp) > curve.level_at(before["xp"]):
            await self._announce(member, channel, config)

    async def _announce(self, member, origin, config: dict):
        where, template = config["announce"], config["announce_message"]
        if where == "off" or not template.strip():
            return
        guild, target = member.guild, member
        try:
            pictures = config["announce_style"] == "image"
            if where != "private":
                target = self._announce_channel(guild, config) if where == "channel" else origin
                self._check_sending(guild, target)
                pictures = pictures and target.permissions_for(guild.me).attach_files
            standing = await self._standing(member)
            message = compose(template, member, self._values(member, standing), config["ping"])
            if pictures and (file := await self._picture("levelup", member, standing)):
                message["file"] = file
            await target.send(**message)
        except LevelsError as error:
            self._note_failure(error.message)
        except discord.HTTPException as error:
            if where == "private":
                self.log.debug("Member %s does not accept direct messages.", member.id)
            else:
                self._note_failure(
                    f"Discord did not accept a level-up message in #{target.name} "
                    f"(error {error.status}, code {error.code})."
                )
        else:
            self.failure = self._logged = None

    @operation
    async def arrived(self, member, came_back: bool):
        """Somebody joined or may take part from now on: give back what they had earned."""
        async with self._lock(member.id):
            if came_back:
                await self.store.forget_given(member.id)  # Discord took the roles when they left.
            row = await self.store.get(member.id)
            if row["xp"]:
                await self._sync_quietly(member, row["xp"], await self.settings.all())

    # ------------------------------------------------------------------ cards

    @staticmethod
    def _values(member, standing: dict) -> dict:
        return values(
            member.display_name, member.name, member.guild.name, standing["xp"], standing["rank"],
            standing["messages"],
        )

    async def _picture(self, kind: str, member, standing: dict) -> discord.File | None:
        try:
            data = await self.cards.for_member(kind, member, standing)
        except Exception:
            # The words matter more than the picture.
            self.log.exception("The %s card could not be drawn. Only text is posted.", kind)
            return None
        level = curve.level_at(standing["xp"])
        return discord.File(io.BytesIO(data), f"{kind}.png", description=f"{member.name}: level {level}")

    @operation
    async def rank_card(self, member) -> dict:
        """What to answer /rank with."""
        if member.bot:
            raise LevelsError("Bots do not earn XP.")
        standing = await self._standing(member)
        if not standing["xp"]:
            raise LevelsError("There is no rank yet. Members earn XP by chatting.")
        file = await self._picture("rank", member, standing)
        if file:
            return {"file": file}
        template = "**{name}** is level {level}, rank #{rank}, with {xp} of {needed} XP to the next level."
        return {"content": compose(template, member, self._values(member, standing), False)["content"]}

    @operation
    async def save_design(self, kind: str, raw) -> dict:
        return await self.cards.save(kind, raw)

    @operation
    async def preview_design(
        self, kind: str, raw, member_id: str, sample: str, name: str
    ) -> tuple[bytes, str, str]:
        """The picture, the characters it leaves out, and the text that is posted above it."""
        guild, member, standing = self.guild, None, None
        if member_id:
            member = guild.get_member(int(member_id)) if guild and member_id.isdecimal() else None
            if member is None:
                raise LevelsError("That member is no longer here. Choose somebody else.", 404)
            standing = await self._standing(member)
        picture, left_out, known = await self.cards.preview(raw, guild, member, standing, sample, name.strip())
        if kind == "rank":
            return picture, left_out, ""
        template = (await self.settings.all())["announce_message"]
        text = fill_in(template, {**known, "player": f"@{known['name']}"})
        return picture, left_out, text.strip()[:MAX_LENGTH]

    @operation
    async def add_background(self, name: str, data: bytes) -> str:
        return await self.cards.add_background(name, data)

    @operation
    async def remove_background(self, background: str):
        await self.cards.remove_background(background)

    # --------------------------------------------------- commands and the page

    @operation
    async def overview(self) -> dict:
        config, guild = await self.settings.all(), self.guild
        return {
            "connected": guild is not None,
            "announce": config["announce"],
            "announce_style": config["announce_style"],
            "problems": self.problems(guild, config) if guild else [],
            "failure": self.failure,
            "progress": dict(self.progress),
        }

    @staticmethod
    def _entry(rank: int | None, member, row: dict) -> dict:
        return {
            "id": str(member.id), "name": member.display_name, "username": member.name, "rank": rank,
            "xp": row["xp"], "messages": row["messages"], **curve.progress(row["xp"]),
        }

    @operation
    async def leaderboard(self, offset: int = 0, limit: int = 10, search: str = "") -> dict:
        guild = self._require_guild()
        people = await self._present(guild)
        if search:
            wanted = search.casefold()
            seen = {member.id for _, member, _ in people}
            # Also who has no XP yet, so that staff can give them some.
            people += [
                (None, member, {"xp": 0, "messages": 0})
                for member in sorted(guild.members, key=lambda member: member.display_name.casefold())
                if not member.bot and member.id not in seen
            ]
            people = [
                entry for entry in people
                if wanted in entry[1].display_name.casefold() or wanted in entry[1].name.casefold()
            ]
        else:
            people = [entry for entry in people if entry[2]["xp"] or entry[2]["messages"]]
        return {"total": len(people), "members": [self._entry(*entry) for entry in people[offset:offset + limit]]}

    @operation
    async def gone(self) -> int:
        """How many members with XP have left."""
        guild = self.guild
        return sum(guild.get_member(row["user_id"]) is None for row in await self.store.all()) if guild else 0

    @operation
    async def forget_gone(self) -> int:
        guild = self._require_guild()
        ids = [row["user_id"] for row in await self.store.all() if guild.get_member(row["user_id"]) is None]
        await self.store.forget(ids)
        return len(ids)

    @operation
    async def change_xp(self, member, action: str, amount: int) -> dict:
        """Give, remove or set somebody's XP. Their role rewards follow."""
        if member.bot:
            raise LevelsError("Bots do not earn XP.")
        async with self._lock(member.id):
            xp = (await self.store.get(member.id))["xp"]
            xp = {"give": xp + amount, "remove": xp - amount, "set": amount}[action]
            xp = max(0, min(curve.MAX_XP, xp))
            await self.store.set_xp(member.id, xp)
            await self._sync_quietly(member, xp, await self.settings.all())
        standing = await self._standing(member)
        return self._entry(standing["rank"], member, standing)

    def member(self, member_id: str):
        member = self._require_guild().get_member(int(member_id)) if member_id.isdecimal() else None
        if member is None:
            raise LevelsError("That member is no longer here.", 404)
        return member

    @operation
    async def reset_all(self):
        self._require_guild()
        await self.store.reset_all()

    @operation
    async def set_reward(self, role, level: int):
        guild = self._require_guild()
        if role is None:
            raise LevelsError("That role does not exist.", 404)
        problem = self.role_problem(guild, role)
        # Its place in the list or a missing permission can still be put right later.
        if problem and "cannot be a reward" in problem:
            raise LevelsError(problem)
        if role.id not in self.rewards and len(self.rewards) >= MAX_REWARDS:
            raise LevelsError(f"There can be up to {MAX_REWARDS} role rewards.")
        await self.store.set_reward(role.id, level)
        self.rewards = await self.store.rewards()

    @operation
    async def remove_reward(self, role_id: int):
        if role_id not in self.rewards:
            raise LevelsError("That role is not a reward.", 404)
        await self.store.remove_reward(role_id)
        self.rewards = await self.store.rewards()

    @operation
    async def exclude(self, kind: str, item_id: int):
        guild = self._require_guild()
        item = guild.get_role(item_id) if kind == "role" else guild.get_channel(item_id)
        if item is None or (kind == "role" and item.is_default()):
            raise LevelsError(f"That {kind} does not exist or cannot be used here.", 404)
        if item_id not in self.excluded and len(self.excluded) >= MAX_EXCLUDED:
            raise LevelsError(f"There can be up to {MAX_EXCLUDED} channels and roles without XP.")
        await self.store.exclude(item_id, kind)
        self.excluded = await self.store.excluded()

    @operation
    async def include(self, item_id: int):
        if item_id not in self.excluded:
            raise LevelsError("That is no longer on the list.", 404)
        await self.store.include(item_id)
        self.excluded = await self.store.excluded()

    def find_members(self, search: str) -> list:
        wanted = search.casefold()
        found = [
            member for member in self._require_guild().members
            if not member.bot and (wanted in member.display_name.casefold() or wanted in member.name.casefold())
        ]
        return sorted(found, key=lambda member: member.display_name.casefold())
