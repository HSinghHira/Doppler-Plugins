"""Keeps the schedules and posts what is due. Commands and the page share this."""

import asyncio
import contextlib
import time
from datetime import UTC, datetime, timedelta, tzinfo

import discord

from .errors import ScheduleError
from .messages import compose
from .spec import MAX_ADDRESS, MAX_NAME, MAX_TEXT, MAX_TITLE, MENTIONS, MOST, check, check_schedule, plan_of
from .store import Store
from .timing import ONCE, coming, describe, following, zone

TICK = 20                # The longest wait before looking at the clock again.
RETRY = 5 * 60
GRACE = 10 * 60          # A restart must not cost a message, even if nothing may be posted late.
PUBLISHING = 15          # Discord allows 10 an hour. discord.py would wait for the next hour.
MAX_MESSAGES = 100
SKIPPED = "The last post was skipped, because the bot was offline or could not post in time."


class ScheduleService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.stopping = False
        self._retry_at: dict[int, float] = {}
        self._lock = asyncio.Lock()          # Held while a message is posted or changed.
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._changed = asyncio.Event()      # Wakes the clock when something may be due sooner.
        self._task: asyncio.Task | None = None

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="scheduled-background")

    async def stop(self):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), 5)
        except TimeoutError:
            self.log.warning("Stopped while a request was still running.")
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise ScheduleError("The plugin is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    def wake(self):
        self._changed.set()

    async def _run(self):
        await self.bot.wait_until_ready()
        while not self.stopping:
            self._changed.clear()
            wait = TICK
            try:
                wait = await self.busy(self.tick())
            except Exception:
                if not self.stopping:
                    self.log.exception("Looking for due messages failed.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), wait)

    # --------------------------------------------------------------- schedule

    async def zone(self) -> tzinfo | None:
        return zone(await self.settings.get("timezone"))

    async def _zone(self) -> tzinfo:
        if (where := await self.zone()) is None:
            raise ScheduleError("The time zone in the settings does not exist. Use a name such as Europe/Berlin.")
        return where

    async def tick(self, now: float | None = None) -> float:
        """Post everything that is due. Returns how many seconds to wait before the next look."""
        fixed = now
        where = await self.zone()
        if self.guild is None or where is None:
            return TICK
        for message in await self.store.all():
            if not message["enabled"]:
                continue
            if message["zone"] != str(where):
                async with self._lock:
                    await self._move(message["id"], where, fixed or time.time())
                continue
            now = fixed or time.time()
            if message["next_at"] <= now and self._retry_at.get(message["id"], 0) <= now:
                async with self._lock:
                    if self.stopping:
                        break
                    # It may have been changed or deleted while another one was posted.
                    message = await self.store.get(message["id"])
                    if message and message["enabled"] and message["next_at"] <= now:
                        await self._deliver(message, where, now)
        now = fixed or time.time()
        moments = [max(message["next_at"], self._retry_at.get(message["id"], 0))
                   for message in await self.store.all() if message["enabled"]]
        return min(max(min(moments, default=now + TICK) - now, 0.5), TICK)

    async def _move(self, message_id: int, where: tzinfo, now: float):
        """Plan a message anew after somebody changed the time zone."""
        message = await self.store.get(message_id)
        if message is None or not message["enabled"]:
            return
        problem = message["problem"]
        next_at = following(plan_of(message["spec"]["schedule"]), where, now)
        if next_at is None:
            problem = "Nothing was posted, because its time had already passed in the new time zone."
        await self.store.change(message_id, next_at=next_at, enabled=next_at is not None, zone=str(where),
                                problem=problem)
        self._retry_at.pop(message_id, None)

    async def _deliver(self, message: dict, where: tzinfo, now: float):
        message_id, due = message["id"], message["next_at"]
        next_at = following(plan_of(message["spec"]["schedule"]), where, now)
        # Before sending, so that trouble with the database cannot make the bot post again and again.
        await self.store.change(message_id, next_at=next_at, enabled=next_at is not None)
        self._retry_at.pop(message_id, None)
        late = min(max(await self.settings.get("late_hours"), 0), 72) * 3600 or GRACE
        if now - due > late:
            reason = f"The last post was skipped: {message['problem']}" if message["problem"] else SKIPPED
            await self.store.change(message_id, problem=self._once(reason))
            self.log.warning("Message %s was skipped, because it was too late to post it.", message_id)
            return
        try:
            posted = await self._post(message, where, now)
        except Exception as error:
            expected = isinstance(error, ScheduleError)
            problem = error.message if expected else "Something went wrong. The details are in the bot's log."
            if not expected:
                self.log.exception("Message %s could not be posted.", message_id)
            elif problem != message["problem"]:
                self.log.warning("Message %s could not be posted: %s", message_id, problem)
            await self.store.change(message_id, next_at=due, enabled=True, problem=problem)
            self._retry_at[message_id] = now + RETRY
        else:
            if posted is None:   # Nobody has written since the last one.
                await self.store.change(message_id, problem="")
                return
            await self.store.change(
                message_id, last_at=int(now), last_message=f"{posted.channel.id} {posted.id}",
                times=message["times"] + 1, problem="",
            )
            if message["spec"]["replace"] and message["last_message"]:
                await self._remove(message["last_message"])
            if message["spec"]["publish"] and (problem := await self._publish(posted)):
                await self.store.change(message_id, problem=problem)

    @staticmethod
    def _once(reason: str) -> str:
        """Without piling up the same words when several posts in a row are skipped."""
        start = "The last post was skipped: "
        return SKIPPED if SKIPPED in reason else start + reason.replace(start, "")

    # ---------------------------------------------------------------- posting

    async def _post(self, message: dict, where: tzinfo, now: float):
        spec = message["spec"]
        channel = self._channel(spec)
        last = f"{channel.id} {channel.last_message_id}"
        if spec["quiet"] and message["last_message"] and last == message["last_message"]:
            return None
        return await self._send(channel, spec, where, now, notify=True)

    async def _send(self, channel, spec: dict, where: tzinfo, now: float, *, notify: bool):
        try:
            return await channel.send(
                **compose(spec, channel.guild, datetime.fromtimestamp(now, where), notify=notify)
            )
        except discord.Forbidden:
            raise ScheduleError(f"Discord does not let the bot post in #{channel.name}.", 403) from None
        except discord.HTTPException as error:
            hint = " Check the address of the picture." if error.status == 400 and spec["image"] else ""
            raise ScheduleError(f"Discord did not take the message (error {error.status}).{hint}", 502) from None
        except (OSError, TimeoutError):
            raise ScheduleError("Discord could not be reached.", 502) from None

    async def _publish(self, posted) -> str | None:
        if not posted.channel.is_news():
            return None
        try:
            await asyncio.wait_for(posted.publish(), PUBLISHING)
        except (discord.HTTPException, OSError, TimeoutError):
            return ("It was posted, but not published to the servers that follow the channel. "
                    "Discord allows 10 an hour.")
        return None

    async def _remove(self, place: str):
        channel_id, message_id = map(int, place.split())
        channel = self.guild.get_channel(channel_id) if self.guild else None
        if isinstance(channel, discord.TextChannel):
            # Somebody may have deleted it, or taken the channel away from the bot.
            with contextlib.suppress(discord.HTTPException, OSError, TimeoutError):
                await channel.get_partial_message(message_id).delete()

    async def post(self, message_id: int) -> str:
        """Post a copy now, without notifying anybody or touching the schedule. Returns the channel's name."""
        message, where = await self._get(message_id), await self._zone()
        channel = self._channel(message["spec"])
        await self._send(channel, message["spec"], where, time.time(), notify=False)
        return channel.name

    # --------------------------------------------------------------- changing

    async def _get(self, message_id: int) -> dict:
        if (message := await self.store.get(message_id)) is None:
            raise ScheduleError("That message does not exist any more.", 404)
        return message

    def _checked(self, values, before: dict | None) -> dict:
        spec, guild = check(values), self._connected()
        if before is None or spec["channel_id"] != before["channel_id"]:
            self._channel(spec)
        mention = spec["mention"]
        if mention not in MENTIONS and (before is None or mention != before["mention"]):
            if int(mention) == guild.id or guild.get_role(int(mention)) is None:
                raise ScheduleError("That role does not exist.")
        return spec

    @staticmethod
    def _first(spec: dict, where: tzinfo, now: float) -> int:
        if (next_at := following(plan_of(spec["schedule"]), where, now)) is None:
            once = spec["schedule"]["repeat"] == ONCE
            raise ScheduleError("That time has already passed. Choose a later one." if once
                                else "With this last day, nothing would be posted any more.")
        return next_at

    async def save(self, message_id: int | None, values, enabled=True) -> dict:
        if not isinstance(enabled, bool):
            raise ScheduleError("'enabled' must be true or false.")
        now = time.time()
        async with self._lock:
            where = await self._zone()
            before = await self._get(message_id) if message_id is not None else None
            spec = self._checked(values, before and before["spec"])
            if before is None and await self.store.count() >= MAX_MESSAGES:
                raise ScheduleError(f"There can be at most {MAX_MESSAGES} messages. Delete one first.")
            same = (before and before["enabled"] and before["zone"] == str(where)
                    and before["spec"]["schedule"] == spec["schedule"])
            # Keeps one that is waiting for another attempt, or whose next time was skipped.
            next_at = before["next_at"] if same else self._first(spec, where, now) if enabled else None
            if not enabled:
                next_at = None
            if before is None:
                message_id = await self.store.add(spec, enabled, next_at, str(where))
            else:
                await self.store.change(message_id, spec=spec, enabled=enabled, next_at=next_at, zone=str(where),
                                        problem="")
            self._retry_at.pop(message_id, None)
        self.wake()
        return {"id": str(message_id), "name": spec["name"], "next_at": next_at}

    async def turn(self, message_id: int, enabled) -> dict:
        if not isinstance(enabled, bool):
            raise ScheduleError("'enabled' must be true or false.")
        async with self._lock:
            message, where = await self._get(message_id), await self._zone()
            next_at = message["next_at"] if message["enabled"] else None
            if enabled and not message["enabled"]:
                next_at = self._first(message["spec"], where, time.time())
            await self.store.change(message_id, enabled=enabled, next_at=next_at if enabled else None,
                                    zone=str(where) if enabled and not message["enabled"] else message["zone"],
                                    problem=message["problem"] if enabled and message["enabled"] else "")
            self._retry_at.pop(message_id, None)
        self.wake()
        return {"name": message["spec"]["name"], "next_at": next_at if enabled else None}

    async def skip(self, message_id: int) -> dict:
        """Leave out the next post."""
        async with self._lock:
            message, where = await self._get(message_id), await self._zone()
            if not message["enabled"] or message["zone"] != str(where):
                raise ScheduleError("Nothing is planned for this message.")
            next_at = following(plan_of(message["spec"]["schedule"]), where, max(message["next_at"], time.time()))
            if next_at is None:
                raise ScheduleError("There is no later post. Pause or delete the message instead.")
            await self.store.change(message_id, next_at=next_at, problem="")
            self._retry_at.pop(message_id, None)
        return {"name": message["spec"]["name"], "next_at": next_at}

    async def delete(self, message_id: int) -> str:
        async with self._lock:
            message = await self._get(message_id)
            await self.store.delete(message_id)
            self._retry_at.pop(message_id, None)
        return message["spec"]["name"]

    # ---------------------------------------------------------------- Discord

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise ScheduleError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    @staticmethod
    def missing(channel, card: bool = True) -> list[str]:
        permissions = channel.permissions_for(channel.guild.me)
        needed = [("view_channel", "View Channel"), ("send_messages", "Send Messages")]
        if card:
            needed.append(("embed_links", "Embed Links"))
        return [name for key, name in needed if not getattr(permissions, key)]

    def _channel(self, spec: dict) -> discord.TextChannel:
        channel = self._connected().get_channel(int(spec["channel_id"]))
        if not isinstance(channel, discord.TextChannel):
            raise ScheduleError("The channel is not a text channel or no longer exists. Choose another one.")
        if missing := self.missing(channel, spec["style"] == "card"):
            raise ScheduleError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        return channel

    def _trouble(self, message: dict) -> str | None:
        """What is or will be in the way of this message."""
        if not message["enabled"] or self.guild is None:
            return message["problem"] or None
        spec = message["spec"]
        try:
            channel = self._channel(spec)
        except ScheduleError as error:
            return error.message
        mention, may = spec["mention"], channel.permissions_for(channel.guild.me).mention_everyone
        if mention in ("everyone", "here") and not may:
            return f"Nobody is notified: give the bot Mention Everyone in #{channel.name}."
        if mention not in MENTIONS:
            role = channel.guild.get_role(int(mention))
            if role is None:
                return "The role to notify no longer exists."
            if not role.mentionable and not may:
                return f"Nobody is notified: make @{role.name} mentionable, or give the bot Mention Everyone."
        return message["problem"] or None

    # ---------------------------------------------------------------- reading

    async def options(self) -> dict:
        guild = self._connected()
        everyone = guild.me.guild_permissions.mention_everyone
        channel = guild.get_channel(await self.settings.get("default_channel_id"))
        role = guild.get_role(await self.settings.get("default_role_id"))
        return {
            # Only what exists: the form would otherwise show a deleted channel or role.
            "usual": {"channel_id": str(channel.id) if channel else "", "mention": str(role.id) if role else "none"},
            "channels": [
                {"id": str(channel.id), "name": channel.name, "category": category.name if category else "",
                 "missing": self.missing(channel), "news": channel.is_news()}
                for category, channels in guild.by_category() for channel in channels
                if isinstance(channel, discord.TextChannel)
            ],
            "roles": [
                {"id": str(role.id), "name": role.name, "mentionable": role.mentionable or everyone}
                for role in sorted(guild.roles, reverse=True) if not role.is_default()
            ],
            "everyone": everyone,
        }

    def _status(self, message: dict, where: tzinfo | None, now: float) -> str:
        if message["enabled"]:
            return "on"
        plan = plan_of(message["spec"]["schedule"])
        return "finished" if where and following(plan, where, now) is None else "paused"

    async def overview(self) -> dict:
        where, guild, now = await self.zone(), self.guild, time.time()
        local = datetime.fromtimestamp(now, where or UTC)
        messages = []
        for message in await self.store.all():
            spec, next_at = message["spec"], message["next_at"]
            if message["enabled"] and where and message["zone"] != str(where):
                next_at = following(plan_of(spec["schedule"]), where, now)   # What the next tick will store.
            channel = guild.get_channel(int(spec["channel_id"])) if guild else None
            messages.append({
                "id": str(message["id"]), "spec": spec, "enabled": message["enabled"],
                "status": self._status(message, where, now), "summary": describe(plan_of(spec["schedule"])),
                "next_at": next_at, "last_at": message["last_at"], "times": message["times"],
                "retrying": message["id"] in self._retry_at, "channel": channel.name if channel else None,
                "problem": self._trouble(message),
            })
        return {
            "connected": guild is not None, "server": guild.name if guild else None,
            "members": guild.member_count if guild else None,
            "zone": str(where) if where else None,
            # The next full hour, as a start for a new message.
            "soon": (local + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00"),
            "messages": messages,
            "limits": {"messages": MAX_MESSAGES, "name": MAX_NAME, "title": MAX_TITLE, "address": MAX_ADDRESS,
                       "text": MAX_TEXT, "every": MOST},
        }

    async def preview(self, schedule) -> dict:
        """The next times for a schedule that is still being edited."""
        plan = plan_of(check_schedule(schedule))
        return {"summary": describe(plan), "times": coming(plan, await self._zone(), time.time(), 5)}
