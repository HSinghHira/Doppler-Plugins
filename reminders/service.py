"""Keeps the reminders and delivers them. Commands, buttons and the page share this."""

import asyncio
import contextlib
import time
import weakref
from datetime import datetime, timedelta, tzinfo

import discord

from .errors import ReminderError
from .messages import MAX_TEXT, buttons, card, closed, one_line, only
from .neighbour import objects
from .store import Store, due
from .when import REPEATS, following, parse, zone

TICK = 30                 # The longest wait before looking at the clock again.
RETRY = 5 * 60
GIVE_UP = 24 * 3600
KEEP = 30 * 86400         # How long one that is over can still be put off.
CLEAN = 3600
PER_PAGE = 50
NOT_SENT = "It could not be delivered, because you do not accept direct messages from this server."


class Unreachable(Exception):
    """Trying again does not help. The message is for the member."""


class ReminderService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.forms = weakref.WeakSet()       # Open forms, which must not answer after a reload.
        self.stopping = False
        self._retry_at: dict[int, float] = {}
        self._clean_at = 0.0
        self._lock = asyncio.Lock()          # Held while a reminder is delivered or changed.
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._changed = asyncio.Event()      # Wakes the clock when something may be due sooner.
        self._task: asyncio.Task | None = None

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="reminders-background")

    async def stop(self):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        for form in list(self.forms):
            form.stop()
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
            raise ReminderError("The plugin is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    async def _run(self):
        await self.bot.wait_until_ready()
        while not self.stopping:
            self._changed.clear()
            wait = TICK
            try:
                wait = await self.busy(self.tick())
            except Exception:
                if not self.stopping:
                    self.log.exception("Looking for due reminders failed.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), wait)

    # --------------------------------------------------------------- settings

    async def zone(self) -> tzinfo | None:
        return zone(await self.settings.get("timezone"))

    async def zone_of(self, user_id: int) -> tuple[tzinfo, bool]:
        """The member's time zone, and whether they chose it themselves."""
        own = await self.store.zone(user_id)
        if own and (where := zone(own)):
            return where, True
        return await self.zone() or zone("UTC"), False

    async def set_zone(self, user_id: int, name: str | None) -> str:
        if name is not None:
            where = zone(name) if name.strip() and len(name) <= 64 else None
            if where is None:
                raise ReminderError("That time zone does not exist. Choose one from the list, such as Europe/Berlin.")
            name = str(where)
        await self.store.set_zone(user_id, name)
        return str((await self.zone_of(user_id))[0])

    async def most(self) -> int:
        return min(max(await self.settings.get("most"), 1), 100)

    # --------------------------------------------------------------- delivery

    async def tick(self, now: float | None = None) -> float:
        """Deliver everything that is due. Returns how many seconds to wait before the next look."""
        fixed = now
        now = fixed or time.time()
        if self.guild is None:
            return TICK
        if now >= self._clean_at:
            await self.store.delete_old(int(now) - KEEP)
            self._clean_at = now + CLEAN
        for reminder_id in await self.store.due(int(now)):
            if self._retry_at.get(reminder_id, 0) > now:
                continue
            async with self._lock:
                if self.stopping:
                    break
                # It may have been changed or deleted while another one was delivered.
                reminder = await self.store.get(reminder_id)
                if reminder and (at := due(reminder)) is not None and at <= now:
                    await self._deliver(reminder, at, now)
        now = fixed or time.time()
        soonest = await self.store.soonest(int(now))
        moments = [*self._retry_at.values(), *([soonest] if soonest else [])]
        return min(max(min(moments, default=now + TICK) - now, 0.5), TICK)

    async def _deliver(self, reminder: dict, at: int, now: float):
        reminder_id, next_at = reminder["id"], reminder["next_at"]
        self._retry_at.pop(reminder_id, None)
        if next_at is not None and next_at <= now:
            next_at = following(reminder["first_at"], reminder["repeat"], zone(reminder["zone"]) or zone("UTC"), now)
        # Before sending, so that trouble with the database cannot make the bot send again and again.
        await self.store.change(reminder_id, next_at=next_at, snooze_at=None)
        sent = {"last_at": int(now), "problem": ""}
        try:
            if (member := await self._member(reminder["user_id"])) is None:
                await self.store.delete(reminder_id)     # They left the server.
                return
            await self._send(member, reminder, at, now)
            sent["times"] = reminder["times"] + 1
        except Unreachable as error:
            sent["problem"] = str(error)
        except Exception as error:
            if not isinstance(error, (discord.HTTPException, OSError, TimeoutError)):
                self.log.exception("Reminder %s could not be delivered.", reminder_id)
            if now - at < GIVE_UP:
                await self.store.change(reminder_id, snooze_at=at,
                                        problem="Discord did not take it. The bot tries again within 5 minutes.")
                self._retry_at[reminder_id] = now + RETRY
                return
            self.log.warning("Gave up on reminder %s after a day.", reminder_id)
            sent["problem"] = "It could not be delivered, because Discord did not take it for a day."
        await self.store.change(reminder_id, **sent)

    async def _member(self, user_id: int) -> discord.Member | None:
        if (member := self.guild.get_member(user_id)) is not None:
            return member
        try:
            return await self.guild.fetch_member(user_id)
        except discord.NotFound:
            return None

    async def _send(self, member, reminder: dict, at: int, now: float):
        note = ""
        if reminder["channel_id"]:
            try:
                channel = await self._channel(reminder["channel_id"])
                await self._check_channel(member, channel, reminder["text"])
                await channel.send(f"🔔 {member.mention}", embed=card(reminder, at, now), view=buttons(reminder),
                                   allowed_mentions=only(member.id))
                return
            except ReminderError as error:
                note = f"You wanted this in a channel, but: {error.message}"
            except (discord.Forbidden, discord.NotFound):
                note = "You wanted this in a channel, but Discord does not let the bot post there any more."
        try:
            await member.send(embed=card(reminder, at, now, note), view=buttons(reminder),
                              allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            await self._knock(member, reminder)

    async def _knock(self, member, reminder: dict):
        """Say in the channel for it that there is a reminder, without saying what it is."""
        channel = self.guild.get_channel(await self.settings.get("channel_id"))
        if not isinstance(channel, discord.TextChannel) or self.missing(channel) \
                or not channel.permissions_for(member).view_channel:
            raise Unreachable(NOT_SENT)
        try:
            await channel.send(**closed(reminder))
        except (discord.Forbidden, discord.NotFound):
            raise Unreachable(NOT_SENT) from None

    # --------------------------------------------------------------- channels

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    async def _channel(self, channel_id: int):
        """Also threads that went to sleep, which are not in the cache."""
        channel = self.guild.get_channel(channel_id) or self.guild.get_thread(channel_id)
        return channel or await self.bot.fetch_channel(channel_id)

    @staticmethod
    def missing(channel, who=None) -> list[str]:
        """Permissions that the bot lacks for posting a reminder, or that a member lacks for writing."""
        permissions = channel.permissions_for(who or channel.guild.me)
        send = "send_messages_in_threads" if isinstance(channel, discord.Thread) else "send_messages"
        needed = ["view_channel", send] if who else ["view_channel", send, "embed_links"]
        return [name.replace("_", " ").title().replace(" In ", " in ")
                for name in needed if not getattr(permissions, name)]

    async def _check_channel(self, member, channel, text: str):
        """Members get no further through the bot than by themselves."""
        if not await self.settings.get("public"):
            raise ReminderError("Reminders in channels are turned off on this server.", 403)
        if channel is None or not hasattr(channel, "send"):
            raise ReminderError("Nothing can be posted in that channel.")
        if self.missing(channel, member):
            raise ReminderError(f"You cannot write in #{channel.name} yourself.", 403)
        if missing := self.missing(channel):
            raise ReminderError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        if await objects(self.bot, text, self.log):
            raise ReminderError("This server's filters do not allow that text in a channel.", 403)

    # --------------------------------------------------------------- changing

    @staticmethod
    def _text(text: str) -> str:
        text = text.replace("\\n", "\n").strip()
        if len(text) > MAX_TEXT:
            raise ReminderError(f"A reminder can have at most {MAX_TEXT} characters.")
        try:
            text.encode()
        except UnicodeEncodeError:
            raise ReminderError("The text contains characters that cannot be saved.") from None
        return text

    async def _times(self, when: str, repeat: str, where: tzinfo, now: float) -> tuple[int, bool]:
        if repeat not in REPEATS:
            raise ReminderError("Choose one of the suggested ways to repeat.")
        if repeat and not await self.settings.get("repeats"):
            raise ReminderError("Repeating reminders are turned off on this server.", 403)
        first, clock = parse(when, where, now)
        # A weekend is not one of the days for Monday to Friday.
        return (following(first, repeat, where, first - 1) if repeat else first), clock

    async def create(self, member, when: str, text: str, *, repeat: str = "", channel=None, link: str = "") -> dict:
        now, (where, own) = time.time(), await self.zone_of(member.id)
        text = self._text(text)
        if not text and not link:
            raise ReminderError("Write what I should remind you of.")
        first, clock = await self._times(when, repeat, where, now)
        if channel is not None:
            await self._check_channel(member, channel, text)
        async with self._lock:       # So that the limit holds for two at once.
            if await self.store.count(member.id) >= (most := await self.most()):
                raise ReminderError(f"You can have at most {most} reminders. Delete one with `/reminders delete`.")
            reminder_id = await self.store.add(
                user_id=member.id, text=text, link=link, channel_id=channel.id if channel else 0, repeat=repeat,
                zone=str(where), first_at=first, next_at=first, created_at=int(now),
            )
        self._changed.set()
        # Only worth a word if the time depends on it and they never said where they live.
        return {**await self.store.get(reminder_id), "guessed": None if own or not clock else str(where)}

    async def own(self, user_id: int, reminder_id: int) -> dict:
        reminder = await self.store.get(reminder_id)
        if reminder is None:
            raise ReminderError("That reminder does not exist any more.", 404)
        if reminder["user_id"] != user_id:
            raise ReminderError("This is somebody else's reminder. Make your own with `/remind`.", 403)
        return reminder

    async def change(self, member, reminder_id: int, when: str | None, text: str | None, repeat: str | None) -> dict:
        now, (where, _) = time.time(), await self.zone_of(member.id)
        if when is None and text is None and repeat is None:
            raise ReminderError("Say what to change: the time, the text or how often it repeats.")
        async with self._lock:
            before = await self.own(member.id, reminder_id)
            if due(before) is None and when is None:
                raise ReminderError("That reminder is over. Give it a new time as well.")
            values = {"problem": ""}
            if text is not None:
                values["text"] = self._text(text)
                if not values["text"] and not before["link"]:
                    raise ReminderError("Write what I should remind you of.")
                if before["channel_id"]:
                    await self._check_channel(member, await self._find(before["channel_id"]), values["text"])
            if when is not None or repeat is not None:
                again = before["repeat"] if repeat is None else repeat
                if when is not None:
                    first, _ = await self._times(when, again, where, now)
                elif again and not await self.settings.get("repeats"):
                    raise ReminderError("Repeating reminders are turned off on this server.", 403)
                elif again not in REPEATS:
                    raise ReminderError("Choose one of the suggested ways to repeat.")
                else:
                    # The next time stays, in the time zone it was made in.
                    first, where = due(before), zone(before["zone"]) or where
                    first = following(first, again, where, first - 1) if again else first
                values |= {"repeat": again, "first_at": first, "next_at": first, "snooze_at": None, "zone": str(where)}
            if due(before) is None and await self.store.count(member.id) >= (most := await self.most()):
                raise ReminderError(f"You can have at most {most} reminders. Delete one with `/reminders delete`.")
            await self.store.change(reminder_id, **values)
            self._retry_at.pop(reminder_id, None)
        self._changed.set()
        return await self.own(member.id, reminder_id)

    async def _find(self, channel_id: int):
        try:
            return await self._channel(channel_id)
        except (discord.Forbidden, discord.NotFound):
            raise ReminderError("The channel of this reminder is gone. Delete it and make a new one.") from None
        except (discord.HTTPException, OSError, TimeoutError):
            raise ReminderError("Discord could not be reached. Try again in a moment.", 502) from None

    async def snooze(self, user_id: int, reminder_id: int, how: str) -> int:
        """Send it once more later. One that repeats keeps its own times as well."""
        now = time.time()
        async with self._lock:
            reminder = await self.own(user_id, reminder_id)
            if how == "day":
                local = datetime.fromtimestamp(now, zone(reminder["zone"]))
                # The same time on the clock, also when the clocks change.
                at = int((local.replace(tzinfo=None) + timedelta(days=1)).replace(tzinfo=local.tzinfo).timestamp())
            else:
                at = int(now) + int(how) * 60
            await self.store.change(reminder_id, snooze_at=at, problem="")
            self._retry_at.pop(reminder_id, None)
        self._changed.set()
        return at

    async def done(self, user_id: int, reminder_id: int):
        async with self._lock:
            if await self.store.get(reminder_id) is None:
                return
            reminder = await self.own(user_id, reminder_id)
            # A later press on an old message must not delete what was put off or repeats.
            if due(reminder) is None:
                await self.store.delete(reminder_id)

    async def stop_repeating(self, user_id: int, reminder_id: int) -> bool:
        """Returns whether it still comes once more, because it was put off."""
        async with self._lock:
            reminder = await self.own(user_id, reminder_id)
            await self.store.change(reminder_id, next_at=None, repeat="")
        return reminder["snooze_at"] is not None

    async def delete(self, reminder_id: int, user_id: int | None = None) -> dict:
        """With a member, only one of their own."""
        async with self._lock:
            reminder = await self.store.get(reminder_id)
            if reminder is None or (user_id is not None and reminder["user_id"] != user_id):
                raise ReminderError("That reminder does not exist any more.", 404)
            await self.store.delete(reminder_id)
            self._retry_at.pop(reminder_id, None)
        return reminder

    async def delete_all(self, user_id: int) -> int:
        """Everything that is kept about a member, except for their time zone."""
        async with self._lock:
            reminders = [*await self.store.waiting(user_id), *await self.store.missed(user_id)]
            for reminder in reminders:
                await self.store.delete(reminder["id"])
                self._retry_at.pop(reminder["id"], None)
        return len(reminders)

    # ---------------------------------------------------------------- reading

    async def problems(self, guild) -> list[str]:
        found = []
        if await self.zone() is None:
            found.append("The time zone in the settings does not exist, so UTC is used. "
                         "Use a name such as Europe/Berlin.")
        channel_id = await self.settings.get("channel_id")
        channel = guild.get_channel(channel_id) if channel_id else None
        if channel_id and not isinstance(channel, discord.TextChannel):
            found.append("The channel for members without direct messages no longer exists or is not a text channel.")
        elif channel is not None and (missing := self.missing(channel)):
            found.append(f"The bot needs {', '.join(missing)} in #{channel.name}.")
        missed = len(await self.store.missed())
        if missed and not channel_id:
            found.append(f"{missed} {'reminder' if missed == 1 else 'reminders'} could not be delivered in the last "
                         "30 days. Choose a channel in the settings for members without direct messages.")
        return found

    async def overview(self, search: str, page: int) -> dict:
        guild = self.guild
        if guild is None:
            return {"connected": False}
        waiting, rows, wanted = await self.store.waiting(), [], search.casefold()
        for reminder in waiting:
            member = guild.get_member(reminder["user_id"])
            name = member.display_name if member else None
            if wanted and wanted not in (name or "").casefold() and wanted != str(reminder["user_id"]):
                continue
            channel_id = reminder["channel_id"]
            channel = (guild.get_channel(channel_id) or guild.get_thread(channel_id)) if channel_id else None
            rows.append({
                "id": str(reminder["id"]), "member_id": str(reminder["user_id"]), "member": name,
                "direct": not channel_id, "channel": channel.name if channel else None,
                # What members ask to be told in private stays private.
                "text": one_line(reminder["text"], 300) if channel_id else None,
                "at": due(reminder), "repeat": REPEATS[reminder["repeat"]] if reminder["repeat"] else "",
                "problem": reminder["problem"],
            })
        where = await self.zone()
        return {
            "connected": True, "problems": await self.problems(guild), "zone": str(where or "UTC"),
            "reminders": rows[(page - 1) * PER_PAGE:page * PER_PAGE], "total": len(rows), "per_page": PER_PAGE,
            "counts": {
                "waiting": len(waiting), "members": len({reminder["user_id"] for reminder in waiting}),
                "repeating": sum(bool(reminder["repeat"]) for reminder in waiting),
                "channels": sum(bool(reminder["channel_id"]) for reminder in waiting),
            },
        }
