"""Raid mode: pauses invites and slows chat down while many accounts join, and removes those who came."""

import asyncio
import time
from collections import deque
from datetime import UTC, datetime, timedelta

import discord

from .errors import GuardError
from .messages import raid_alert, raid_buttons
from .powers import BITS, Grip

LOOKBACK = 600              # Seconds before the button is pressed in which somebody counts as part of the raid.
WATCHING = 600              # Seconds in which a rush is followed when raid mode does not start by itself.
RETRY = 300                 # Seconds until what could not be put back is tried again.
MAX_RETRIES = 12
LONGEST = timedelta(hours=23, minutes=55)       # Discord pauses invites for 24 hours at most.
MAX_BULK = 200
MAX_SHOWN = 1000
AUTOMATIC = "Server Guard"


def timestamp(moment: datetime | None) -> int:
    return int(moment.timestamp()) if moment else 0


class RaidMode:
    def __init__(self, service):
        self.service = service
        self.bot, self.log, self.store = service.bot, service.log, service.store
        self.current: dict | None = None    # The raid that is going on: noticed, or with raid mode on.
        self.job = {"raid": 0, "how": "", "running": False, "total": 0, "done": 0, "failed": 0}
        self.settle = 3.0
        self._joins: deque = deque()
        self._state = asyncio.Lock()        # Starting and ending.
        self._chat = asyncio.Lock()         # Changing channels, which can take a while.
        self._tasks: set[asyncio.Task] = set()
        self._timer: asyncio.Task | None = None
        self._update: asyncio.Task | None = None
        self._retries = 0
        self._ended: set[int] = set()      # Our own pauses that are over.

    # -------------------------------------------------------------- life cycle

    async def start(self):
        """Go on where the bot stopped."""
        raids = await self.store.raids(1)
        if raids and raids[0]["state"] != "over":
            self.current = raids[0]
            self._set_timer()
        self._background(self._resume())

    async def _resume(self):
        if not await self._connected():
            return
        raid = self.current
        if raid and raid["state"] == "on":
            await self._slow_down(raid["id"])
        for old in await self.store.unrestored():
            await self._restore(old["id"])

    async def _connected(self) -> bool:
        """Wait for Discord, but not longer than until the plugin stops."""
        closing = asyncio.ensure_future(self.service.closing.wait())
        ready = asyncio.ensure_future(self.bot.wait_until_ready())
        try:
            await asyncio.wait((closing, ready), return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiting in (closing, ready):
                waiting.cancel()
        return not self.service.stopping and self.service.guild is not None

    def _background(self, work) -> asyncio.Task:
        """Runs in the background, and is waited for when the plugin stops."""

        async def run():
            try:
                await self.service.busy(work)
            except GuardError:
                pass
            except Exception:
                self.log.exception("Raid mode could not finish something.")

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _pause(self, seconds: float) -> bool:
        """Sleep. False if the plugin stops meanwhile."""
        try:
            await asyncio.wait_for(self.service.closing.wait(), seconds)
        except TimeoutError:
            return True
        return False

    def _set_timer(self):
        if self._timer:
            self._timer.cancel()
        raid = self.current

        async def expire():
            # Nothing is being done while it waits, so stop() must not wait for it.
            if await self._pause(max(0, raid["until_at"] - time.time())):
                while self.service.guild is None:
                    if not await self._pause(30):
                        return
                self._background(self.end("", raid["id"]))

        self._timer = asyncio.create_task(expire())

    def cancel(self):
        for task in (self._timer, self._update):
            if task:
                task.cancel()

    # ---------------------------------------------------------------- joining

    async def joined(self, member):
        guild = self.service.guild
        if guild is None or member.guild.id != guild.id or member.bot:
            return
        config, now = await self.service.config(), time.monotonic()
        self._joins.append((now, member))
        while self._joins and self._joins[0][0] < now - config["raid_seconds"]:
            self._joins.popleft()
        if self.current is None and (config["raid_start"] == "off" or len(self._joins) < config["raid_joins"]):
            return
        async with self._state:
            if self.current:
                await self.store.add_raider(self.current["id"], member.id, member.name, timestamp(member.joined_at))
                self._update_soon()
                return
            # Another member may have started it, and somebody may have ended it while this one waited.
            if len(self._joins) < config["raid_joins"]:
                return
            await self._begin(guild, "rush", "", [member for _, member in self._joins],
                              config["raid_start"] == "auto", config)

    async def left(self, guild_id: int, user_id: int):
        if self.service.guild and self.service.guild.id == guild_id:
            await self.store.raider_left(user_id)

    # ------------------------------------------------------- starting, ending

    async def turn_on(self, who: str, minutes: int | None = None) -> dict:
        """Somebody pressed the button."""
        guild, config = self.service.require_guild(), await self.service.config()
        if minutes is not None:
            config["raid_minutes"] = minutes
        async with self._state:
            if self.current is None:
                since = datetime.now(UTC) - timedelta(seconds=LOOKBACK)
                recent = [member for member in guild.members
                          if not member.bot and member.joined_at and member.joined_at >= since]
                return await self._begin(guild, "button", who, recent, True, config)
            if self.current["state"] == "on":
                raise GuardError("Raid mode is on already.", 409)
            await self._enable(guild, who, config)
            await self._report()
            return self.current

    async def _begin(self, guild, cause: str, who: str, members: list, enable: bool, config: dict) -> dict:
        number = await self.store.add_raid(cause, int(time.time()) + WATCHING)
        for member in members:
            await self.store.add_raider(number, member.id, member.name, timestamp(member.joined_at))
        self.current = await self.store.raid(number)
        if enable:
            await self._enable(guild, who, config)
        else:
            self._set_timer()
        await self._report(loud=cause == "rush")
        return self.current

    async def _enable(self, guild, who: str, config: dict):
        number, until = self.current["id"], int(time.time()) + config["raid_minutes"] * 60
        saved, problems = {"channels": {}, "slow": config["raid_slowmode"]}, []
        for old in await self.store.unrestored():
            # It still has the values from before that raid, which are the right ones to go back to.
            saved["channels"] |= old["saved"].get("channels", {})
            await self.store.change_raid(old["id"], saved={})
        if config["raid_invites"]:
            # If staff paused them already, that is theirs to end.
            # discord.py may still show the pause of the raid that has just ended.
            if guild.invites_paused() and timestamp(guild.invites_paused_until) not in self._ended:
                saved["paused"] = True
            else:
                until_at = datetime.fromtimestamp(time.time(), UTC) + min(
                    timedelta(minutes=config["raid_minutes"]), LONGEST)
                saved["invites"] = int(until_at.timestamp())
                # Written down first. Discord also ends this by itself, should the bot not be there to do it.
                await self.store.change_raid(number, saved=saved)
                try:
                    await guild.edit(invites_disabled_until=until_at, reason="Server Guard: raid mode")
                except discord.HTTPException:
                    del saved["invites"]
                    problems.append("Invites could not be paused. The bot needs Manage Server.")
        await self.store.change_raid(number, state="on", until_at=until, started_by=who[:100] or AUTOMATIC, saved=saved,
                                     problem=" ".join(problems))
        self.current = await self.store.raid(number)
        self._set_timer()
        if config["raid_slowmode"]:
            self._background(self._slow_down(number))

    async def end(self, who: str, number: int | None = None) -> dict:
        """Turn raid mode off and put everything back. Without `who`, its time is over."""
        self.service.require_guild()
        async with self._state:
            raid = self.current
            if raid is None or (number is not None and raid["id"] != number):
                raise GuardError("Raid mode is not on.", 409)
            # A rush that is over must not start it again right away.
            self._joins.clear()
            await self.store.change_raid(raid["id"], state="over", ended_at=int(time.time()), ended_by=who[:100])
            self.current = None
            self._retries = 0
            if self._timer:
                self._timer.cancel()
            problem = await self._resume_invites(raid["id"])
        self._background(self._restore(raid["id"]))
        return {"problem": problem}

    async def _resume_invites(self, number: int) -> str:
        """Returns what went wrong."""
        raid, guild = await self.store.raid(number), self.service.guild
        ours = raid["saved"].get("invites")
        if not ours or guild is None:
            return ""
        now = timestamp(guild.invites_paused_until)
        problem = ""
        if ours > time.time() and (not now or abs(now - ours) <= 60):   # Otherwise staff chose another time.
            try:
                await guild.edit(invites_disabled_until=None, reason="Server Guard: raid mode is over")
                self._ended.add(ours)
            except discord.HTTPException:
                problem = "Invites could not be opened again. Do it in Discord, or they open by themselves later."
        saved = {key: value for key, value in raid["saved"].items() if key != "invites"}
        await self.store.change_raid(number, saved=saved, problem=problem)
        return problem

    # ------------------------------------------------------------------- chat

    def _chats(self, guild, config: dict) -> list[discord.TextChannel]:
        """Text channels in which somebody who is not staff can write."""
        roles = [role for role in guild.roles
                 if role.is_default() or not (role.managed or role.permissions.value & BITS)]
        own = (config["trap_channel_id"], config["log_channel_id"])

        def open_to(channel, role) -> bool:
            rights = channel.permissions_for(role)
            return rights.view_channel and rights.send_messages

        return [channel for channel in guild.channels if isinstance(channel, discord.TextChannel)
                and channel.id not in own and any(open_to(channel, role) for role in roles)]

    async def _slow_down(self, number: int):
        guild, config = self.service.guild, await self.service.config()
        if guild is None:
            return
        async with self._chat:
            raid = await self.store.raid(number)
            slow, missed = raid["saved"].get("slow", 0), []
            if raid["state"] != "on" or not slow:
                return
            todo, kept = [], dict(raid["saved"].get("channels", {}))
            for channel in self._chats(guild, config):
                if channel.slowmode_delay >= slow:
                    continue
                if not channel.permissions_for(guild.me).manage_channels:
                    missed.append(f"#{channel.name}")
                    continue
                before, _ = kept.get(str(channel.id), (channel.slowmode_delay, slow))
                kept[str(channel.id)] = [before, slow]
                todo.append(channel)
            # Written down first, so that everything is put back even if the bot stops in between.
            async with self._state:
                raid = await self.store.raid(number)
                if raid["state"] != "on":
                    return
                await self.store.change_raid(number, saved={**raid["saved"], "channels": kept})
            for channel in todo:
                if self.service.stopping or not self.current or self.current["id"] != number:
                    return
                if not await self._set_slowmode(channel, slow, "Server Guard: raid mode"):
                    missed.append(f"#{channel.name}")
            if missed and self.current:
                raid = await self.store.raid(number)
                names = ", ".join(missed[:10]) + (f" and {len(missed) - 10} more" if len(missed) > 10 else "")
                await self.store.change_raid(number, problem=" ".join(filter(None, (
                    raid["problem"], f"No slow mode in {names}. The bot needs Manage Channels there."))))
        await self._report(number)

    @staticmethod
    async def _set_slowmode(channel, seconds: int, reason: str) -> bool:
        try:
            await asyncio.wait_for(channel.edit(slowmode_delay=seconds, reason=reason), 20)
        except discord.NotFound:
            return True     # There is nothing left to change.
        except (discord.HTTPException, TimeoutError):
            return False
        return True

    async def _restore(self, number: int):
        """Put slow mode back to what it was. What fails is tried again later."""
        guild = self.service.guild
        if guild is None:
            return
        async with self._chat:
            raid = await self.store.raid(number)
            if raid["state"] != "over":
                return
            channels = dict(raid["saved"].get("channels", {}))
            failed = []
            for channel_id, (before, during) in list(channels.items()):
                if self.service.stopping:
                    break
                if self.current and self.current["state"] == "on":
                    break       # The next raid has taken over what is left.
                channel = guild.get_channel(int(channel_id))
                # Somebody who chose another value since then keeps it. discord.py may not know ours yet.
                if channel is not None and channel.slowmode_delay in (before, during):
                    if not await self._set_slowmode(channel, before, "Server Guard: raid mode is over"):
                        failed.append(f"#{channel.name}")
                        continue
                del channels[channel_id]
            async with self._state:
                raid = await self.store.raid(number)
                if raid["saved"]:       # Empty once another raid has taken it over.
                    values = {"saved": {"channels": channels} if channels else {}}
                    if failed:
                        values["problem"] = (f"Slow mode could not be put back in {', '.join(failed[:10])}. The bot "
                                             "needs Manage Channels there, and tries again by itself.")
                    elif raid["problem"].startswith(("Slow mode could", "No slow mode")):
                        values["problem"] = ""
                    await self.store.change_raid(number, **values)
        await self._report(number)
        if failed and self._retries < MAX_RETRIES:
            self._retries += 1

            async def again():
                if await self._pause(RETRY):
                    self._background(self._restore(number))

            task = asyncio.create_task(again())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def restore_again(self, number: int):
        raid = await self.store.raid(number)
        if raid is None or raid["state"] != "over" or not raid["saved"]:
            raise GuardError("There is nothing left to put back.", 409)
        self.service.require_guild()
        self._background(self._restore(number))

    # ---------------------------------------------------- removing who joined

    def _obstacle(self, guild, member) -> str:
        """Why this member is not removed with the others, or nothing."""
        if member.id == guild.owner_id or member.id in self.service.trusted or Grip(member).any:
            return "Staff or trusted"
        if member.top_role >= guild.me.top_role:
            return "Has a role above the bot's own"
        return ""

    async def remove(self, number: int, how: str, last: int, keep=(), user=None) -> int:
        """Remove everybody who came with this raid, up to the last one that was shown. Returns how many."""
        guild = self.service.require_guild()
        if how not in ("kick", "ban"):
            raise GuardError("'how' must be kick or ban.")
        permission, name = f"{how}_members", f"{how.title()} Members"
        if user is not None and not getattr(user.guild_permissions, permission):
            raise GuardError(f"You need the {name} permission to do that.", 403)
        if not getattr(guild.me.guild_permissions, permission):
            raise GuardError(f"The bot needs {name}.", 409)
        raid = await self.store.raid(number)
        if raid is None:
            raise GuardError("That raid does not exist any more.", 404)
        keep, members = set(keep), []
        for raider in await self.store.raiders(number):
            member = guild.get_member(raider["user_id"])
            if raider["status"] == "here" and raider["seq"] <= last and raider["user_id"] not in keep \
                    and member is not None and not self._obstacle(guild, member):
                members.append(member)
        if not members:
            raise GuardError("There is nobody left to remove.", 409)
        self._begin_job(number, how, len(members))
        self._background(self._work(self._remove(guild, number, how, members)))
        return len(members)

    def _begin_job(self, number: int, how: str, total: int):
        if self.job["running"]:
            raise GuardError("The bot is still busy with the last list. Wait until it is done.", 409)
        self.job = {"raid": number, "how": how, "running": True, "total": total, "done": 0, "failed": 0}

    async def _work(self, work):
        try:
            await work
        finally:
            self.job["running"] = False
        await self._report(self.job["raid"])

    async def _remove(self, guild, number: int, how: str, members: list):
        reason = f"Server Guard: joined in raid #{number}"
        minutes = (await self.service.config())["cleanup_minutes"]
        if how == "ban" and guild.me.guild_permissions.manage_guild:
            for start in range(0, len(members), MAX_BULK):
                if self.service.stopping:
                    return
                batch = members[start:start + MAX_BULK]
                try:
                    result = await guild.bulk_ban(batch, reason=reason, delete_message_seconds=minutes * 60)
                    banned = [user.id for user in result.banned]
                except discord.HTTPException:
                    banned = []
                await self._note(number, "banned", banned, len(batch) - len(banned))
            return
        for member in members:
            if self.service.stopping:
                return
            try:
                if how == "ban":
                    await guild.ban(member, reason=reason, delete_message_seconds=minutes * 60)
                else:
                    await guild.kick(member, reason=reason)
            except discord.HTTPException:
                await self._note(number, "", [], 1)
                continue
            await self._note(number, "banned" if how == "ban" else "kicked", [member.id])
            if how == "kick" and minutes:
                await self.service.clean(guild, member.id, minutes * 60)

    async def _note(self, number: int, status: str, user_ids: list[int], failed: int = 0):
        if user_ids:
            await self.store.mark_raiders(number, user_ids, status)
        self.job["done"] += len(user_ids)
        self.job["failed"] += failed

    async def unban(self, number: int) -> int:
        """Take back the bans of one raid."""
        guild = self.service.require_guild()
        banned = [raider["user_id"] for raider in await self.store.raiders(number) if raider["status"] == "banned"]
        if not banned:
            raise GuardError("Nobody from this raid is banned.", 409)
        if not guild.me.guild_permissions.ban_members:
            raise GuardError("The bot needs Ban Members.", 409)
        self._begin_job(number, "unban", len(banned))

        async def work():
            for user_id in banned:
                if self.service.stopping:
                    return
                try:
                    await guild.unban(discord.Object(user_id), reason=f"Server Guard: taking back raid #{number}")
                except discord.NotFound:
                    pass    # Somebody did it by hand.
                except discord.HTTPException:
                    await self._note(number, "", [], 1)
                    continue
                await self._note(number, "unbanned", [user_id])

        self._background(self._work(work()))
        return len(banned)

    # ------------------------------------------------------------- what is shown

    def _update_soon(self):
        """Many more may be joining. They go into the alert together."""
        if self._update and not self._update.done():
            return
        number = self.current["id"]

        async def update():
            if await self._pause(self.settle):
                self._update = None
                self._background(self._report(number))

        self._update = asyncio.create_task(update())

    async def _report(self, number: int | None = None, loud: bool = False):
        number = number or self.current["id"]
        raid = await self.store.raid(number)
        if raid is None:
            return
        raid["counts"] = await self.store.raider_counts(number)
        raid["last"] = await self.store.last_raider(number)
        place = await self.service.post_alert(
            raid["channel_id"], raid["message_id"], raid_alert(raid), raid_buttons(raid), loud)
        if place:
            await self.store.change_raid(number, channel_id=place[0], message_id=place[1])

    async def describe(self, raid: dict) -> dict:
        counts = await self.store.raider_counts(raid["id"])
        return {
            **{key: raid[key] for key in ("id", "state", "cause", "started_at", "until_at", "ended_at", "started_by",
                                          "ended_by", "problem")},
            "counts": counts, "joined": sum(counts.values()), "slowed": len(raid["saved"].get("channels", {})),
            "paused": "invites" in raid["saved"] or raid["saved"].get("paused", False),
            "unrestored": raid["state"] == "over" and bool(raid["saved"]),
        }

    async def overview(self) -> dict:
        config = await self.service.config()
        return {
            "connected": self.service.guild is not None,
            "current": self.current["id"] if self.current else 0,
            "start": config["raid_start"], "joins": config["raid_joins"], "seconds": config["raid_seconds"],
            "minutes": config["raid_minutes"], "invites": config["raid_invites"], "slowmode": config["raid_slowmode"],
            "raids": [await self.describe(raid) for raid in await self.store.raids(10)], "job": self.job,
        }

    async def members(self, number: int) -> dict:
        guild, found, last = self.service.require_guild(), [], 0
        if await self.store.raid(number) is None:
            raise GuardError("That raid does not exist any more.", 404)
        raiders = await self.store.raiders(number)
        for raider in raiders[:MAX_SHOWN]:
            last = raider["seq"]
            member = guild.get_member(raider["user_id"])
            if member is None and raider["status"] == "here":
                raider["status"] = "left"       # While the bot was not there to see it.
            found.append({
                "id": str(raider["user_id"]), "name": raider["name"], "joined_at": raider["joined_at"],
                "created_at": timestamp(discord.utils.snowflake_time(raider["user_id"])), "status": raider["status"],
                "roles": [role.name for role in member.roles if not role.is_default()] if member else [],
                "obstacle": self._obstacle(guild, member) if member and raider["status"] == "here" else "",
            })
        return {"members": found, "last": last, "total": len(raiders)}
