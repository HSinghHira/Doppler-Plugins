"""Keeps each sticky message at the bottom of its channel. Commands, events and the page share this.

Every channel has a `Sticky` in memory with the messages below it. Once there
are enough, a task of its own posts the message again and deletes the old copy,
so that a slow channel does not hold up the others.
"""

import asyncio
import contextlib
import time
import weakref
from dataclasses import dataclass, field

import discord

from .errors import StickyError
from .spec import LOOK, MAX_ADDRESS, MAX_AFTER, MAX_TEXT, MAX_TITLE, MAX_WAIT, MIN_WAIT, check, compose, excerpt
from .store import Store

SETTLE = 2               # Seconds, so that a quick exchange moves it once.
RETRY = 5 * 60
MAX_STICKIES = 50
REMEMBERED = 200         # Messages below a sticky one. More than it ever takes to move.
LOOK_BACK = 100
# Deleted this many times in a row within seconds of being posted: another bot does not want it here.
SUSPICIOUS, QUICK = 3, 20
UNWANTED = "Something deletes the message again and again, maybe another bot. The next attempt is in 5 minutes."


@dataclass(eq=False)
class Sticky:
    channel_id: int
    spec: dict
    enabled: bool
    message_id: int = 0          # The copy in the channel, or 0 if there is none.
    posted_at: float = 0
    problem: str = ""
    below: set[int] = field(default_factory=set)
    since: float = 0             # When there was first a reason to move.
    retry_at: float = 0
    quick: int = 0
    task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)       # Held while it is posted or changed.
    changed: asyncio.Event = field(default_factory=asyncio.Event)  # Makes the task think again.

    @property
    def due(self) -> bool:
        return self.enabled and (not self.message_id or len(self.below) >= self.spec["after"])

    @property
    def moment(self) -> float:
        """When to post, given that it is due. One that is missing altogether does not wait for long."""
        wait = self.spec["wait"] if self.message_id else MIN_WAIT
        return max(self.since + SETTLE, self.posted_at + wait, self.retry_at)


class StickyService:
    def __init__(self, plugin):
        self.bot, self.log = plugin.bot, plugin.log
        self.store = Store(plugin.ctx.db)
        self.stickies: dict[int, Sticky] = {}
        self.forms = weakref.WeakSet()       # Open forms, which must not answer after a reload.
        self.stopping = False
        self._editing = asyncio.Lock()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._look = asyncio.Event()
        self._task: asyncio.Task | None = None

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()
        for row in await self.store.all():
            self.stickies[row["channel_id"]] = Sticky(**row)

    def begin(self):
        self._look.set()
        self._task = asyncio.create_task(self._run(), name="sticky-background")

    async def stop(self):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        for form in list(self.forms):
            form.stop()
        try:
            await asyncio.wait_for(self._idle.wait(), 5)
        except TimeoutError:
            self.log.warning("Stopped while a request was still running.")
        tasks = [task for task in (self._task, *(sticky.task for sticky in self.stickies.values())) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise StickyError("The plugin is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    def reconnected(self):
        """Messages may have been written or deleted while the bot was away."""
        self._look.set()

    async def _run(self):
        await self.bot.wait_until_ready()
        while not self.stopping:
            try:
                if self._look.is_set():
                    self._look.clear()
                    for sticky in list(self.stickies.values()):
                        await self.busy(self.catch_up(sticky))
                await self.busy(self.tidy())
            except Exception:
                if not self.stopping:
                    self.log.exception("Looking after the sticky messages failed.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._look.wait(), RETRY)

    # ----------------------------------------------------------------- events

    def _counts(self, sticky: Sticky, message) -> bool:
        """Two bots that both want to be last would chase each other, so other bots count only if chosen."""
        stranger = (message.author.bot and message.author.id != self.bot.user.id) or message.webhook_id
        return bool(sticky.spec["bots"] or not stranger)

    def wrote(self, message):
        sticky = self.stickies.get(message.channel.id)
        # The sticky message itself is announced as well, sometimes before send() returns. IDs grow
        # with time, so those up to its own are not below it; `_post` sorts out the early ones.
        if sticky is None or message.id <= sticky.message_id or not self._counts(sticky, message):
            return
        if len(sticky.below) < REMEMBERED:
            sticky.below.add(message.id)
        self.nudge(sticky)

    async def deleted(self, channel_id: int, message_ids):
        sticky = self.stickies.get(channel_id)
        if sticky is None:
            return
        sticky.below.difference_update(message_ids)
        if not sticky.message_id or sticky.message_id not in message_ids:
            return
        now = time.time()
        sticky.quick = sticky.quick + 1 if now - sticky.posted_at < QUICK else 0
        sticky.message_id = 0
        if sticky.quick >= SUSPICIOUS:
            sticky.quick, sticky.retry_at, sticky.problem = 0, now + RETRY, UNWANTED
            self.log.warning("The sticky message in channel %s is deleted again and again.", channel_id)
        self.nudge(sticky)
        async with sticky.lock:
            # A new copy may be there already, and its note must not be overwritten.
            if not sticky.message_id:
                await self.store.posted(channel_id, 0, sticky.posted_at)
                await self.store.trouble(channel_id, sticky.problem)

    async def catch_up(self, sticky: Sticky):
        """Find out what is below the message after the bot was away."""
        channel = self.guild.get_channel(sticky.channel_id) if self.guild else None
        if not sticky.enabled or not isinstance(channel, discord.TextChannel):
            return
        mine = sticky.message_id
        if mine:
            found, below = False, set()
            if channel.permissions_for(channel.guild.me).read_message_history:
                try:
                    async for message in channel.history(limit=LOOK_BACK):
                        if message.id <= mine:
                            found = message.id == mine
                            break
                        if self._counts(sticky, message):
                            below.add(message.id)
                except (discord.HTTPException, OSError, TimeoutError):
                    return
                if sticky.message_id != mine:
                    return   # It moved in the meantime.
                if not found:
                    # Deleted, or so far up that it has to move anyway. Deleting it again does no harm.
                    await self._forget(sticky)
                sticky.below |= below
            elif channel.last_message_id != mine:
                await self._forget(sticky)
        self.nudge(sticky)

    async def _forget(self, sticky: Sticky):
        await self.store.leave(sticky.channel_id, sticky.message_id)
        sticky.message_id = 0
        await self.store.posted(sticky.channel_id, 0, sticky.posted_at)

    # ----------------------------------------------------------------- moving

    def nudge(self, sticky: Sticky):
        """Call this whenever a message may have become due."""
        if self.stopping or not sticky.due:
            sticky.since = 0
        elif not sticky.since:
            sticky.since = time.time()
        sticky.changed.set()
        if sticky.since and (sticky.task is None or sticky.task.done()):
            sticky.task = asyncio.create_task(self._follow(sticky), name=f"sticky-{sticky.channel_id}")

    async def _follow(self, sticky: Sticky):
        while sticky.due and not self.stopping:
            await self.bot.wait_until_ready()
            sticky.changed.clear()
            left = sticky.moment - time.time()
            if left > 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(sticky.changed.wait(), left)
                continue
            with contextlib.suppress(StickyError):   # The plugin is stopping.
                await self.busy(self.move(sticky))

    async def move(self, sticky: Sticky) -> str | None:
        """Post it at the bottom if it is still due. Returns what went wrong."""
        async with sticky.lock:
            if not sticky.due:
                return None
            try:
                await self._post(sticky)
            except Exception as error:
                expected = isinstance(error, StickyError)
                problem = error.message if expected else "Something went wrong. The details are in the bot's log."
                if not expected:
                    self.log.exception("The sticky message in channel %s could not be posted.", sticky.channel_id)
                elif problem != sticky.problem:
                    self.log.warning("The sticky message in channel %s could not be posted: %s",
                                     sticky.channel_id, problem)
                sticky.problem, sticky.retry_at = problem, time.time() + RETRY
                with contextlib.suppress(Exception):   # The reason may be the database.
                    await self.store.trouble(sticky.channel_id, problem)
                return problem
            return None

    async def _post(self, sticky: Sticky):
        channel, old = self._channel(sticky.channel_id, sticky.spec), sticky.message_id
        try:
            posted = await channel.send(**compose(sticky.spec, channel.guild))
        except discord.Forbidden:
            raise StickyError(f"Discord does not let the bot post in #{channel.name}.", 403) from None
        except discord.HTTPException as error:
            hint = " Check the address of the picture." if error.status == 400 and sticky.spec["image"] else ""
            raise StickyError(f"Discord did not take the message (error {error.status}).{hint}", 502) from None
        except (OSError, TimeoutError):
            raise StickyError("Discord could not be reached.", 502) from None
        now = time.time()
        try:
            if old:
                await self.store.leave(channel.id, old)
            await self.store.posted(channel.id, posted.id, now)
        except Exception:
            # Without a note of it, nobody would ever delete this copy.
            await self._erase(channel, posted.id)
            raise
        sticky.message_id, sticky.posted_at, sticky.problem, sticky.retry_at, sticky.since = posted.id, now, "", 0, 0
        sticky.below = {message_id for message_id in sticky.below if message_id > posted.id}
        if old and await self._erase(channel, old):
            await self.store.gone(old)
        self.nudge(sticky)

    @staticmethod
    async def _erase(channel, message_id: int) -> bool:
        """Whether the message is gone for sure."""
        try:
            await channel.get_partial_message(message_id).delete()
        except discord.NotFound:
            return True
        except (discord.HTTPException, OSError, TimeoutError):
            return False
        return True

    async def tidy(self):
        """Delete old copies that could not be deleted before."""
        if self.guild is None:
            return
        for channel_id, message_id in await self.store.leftovers():
            channel = self.guild.get_channel(channel_id)
            if channel is None or await self._erase(channel, message_id):
                await self.store.gone(message_id)

    async def _take_down(self, sticky: Sticky):
        """Remove the copy in Discord. What cannot be deleted now is deleted later."""
        old, sticky.message_id, sticky.since = sticky.message_id, 0, 0
        sticky.below.clear()
        if not old:
            return
        await self.store.leave(sticky.channel_id, old)
        await self.store.posted(sticky.channel_id, 0, sticky.posted_at)
        channel = self.guild.get_channel(sticky.channel_id) if self.guild else None
        if channel is not None and await self._erase(channel, old):
            await self.store.gone(old)

    # --------------------------------------------------------------- changing

    def get(self, channel_id: int) -> Sticky:
        if (sticky := self.stickies.get(channel_id)) is None:
            raise StickyError("There is no sticky message in that channel.", 404)
        return sticky

    async def save(self, channel_id: int, values, *, new: bool = False) -> dict:
        """Create or change the message of a channel. `new` refuses to replace an existing one."""
        spec = check(values)
        async with self._editing:
            sticky = self.stickies.get(channel_id)
            channel = self._connected().get_channel(channel_id)
            if sticky is None:
                channel = self._channel(channel_id, spec)
                if len(self.stickies) >= MAX_STICKIES:
                    raise StickyError(f"There can be at most {MAX_STICKIES} sticky messages. Delete one first.")
                sticky = Sticky(channel_id, spec, True)
                await self.store.save(channel_id, spec, True)
                self.stickies[channel_id] = sticky
                looks_new = True
            elif new:
                raise StickyError("That channel already has a sticky message. Change that one instead.", 409)
            else:
                async with sticky.lock:
                    looks_new = any(spec[key] != sticky.spec[key] for key in LOOK)
                    await self.store.save(channel_id, spec, sticky.enabled)
                    sticky.spec = spec
            problem = await self._refresh(sticky, looks_new or bool(sticky.problem))
        return {"channel": channel.name if channel else None, "enabled": sticky.enabled, "problem": problem}

    async def turn(self, channel_id: int, enabled) -> dict:
        if not isinstance(enabled, bool):
            raise StickyError("'enabled' must be true or false.")
        async with self._editing:
            sticky, guild = self.get(channel_id), self._connected()
            if enabled:
                self._channel(channel_id, sticky.spec)
            changed = sticky.enabled != enabled
            async with sticky.lock:
                await self.store.save(channel_id, sticky.spec, enabled)
                sticky.enabled = enabled
                if not enabled:
                    sticky.problem = ""
                    await self.store.trouble(channel_id, "")
                    await self._take_down(sticky)
            problem = await self._refresh(sticky, changed)
            channel = guild.get_channel(channel_id)
        return {"channel": channel.name if channel else None, "enabled": enabled, "problem": problem}

    async def _refresh(self, sticky: Sticky, now: bool) -> str | None:
        """Show a change right away, so that whoever made it sees the result or the reason."""
        problem = None
        if now and sticky.enabled:
            async with sticky.lock:
                sticky.retry_at = sticky.quick = 0
                if sticky.message_id:
                    await self._forget(sticky)
            problem = await self.move(sticky)
            await self.tidy()
        self.nudge(sticky)
        return problem

    async def delete(self, channel_id: int) -> str | None:
        """Returns the name of the channel, if it still exists."""
        async with self._editing:
            sticky, guild = self.get(channel_id), self._connected()
            async with sticky.lock:
                sticky.enabled = False
                await self._take_down(sticky)
                await self.store.delete(channel_id)
                del self.stickies[channel_id]
            self.nudge(sticky)   # Ends its task.
            channel = guild.get_channel(channel_id)
        return channel.name if channel else None

    # ---------------------------------------------------------------- Discord

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise StickyError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    @staticmethod
    def missing(channel, card: bool = True) -> list[str]:
        permissions = channel.permissions_for(channel.guild.me)
        needed = [("view_channel", "View Channel"), ("send_messages", "Send Messages")]
        if card:
            needed.append(("embed_links", "Embed Links"))
        return [name for key, name in needed if not getattr(permissions, key)]

    def _channel(self, channel_id: int, spec: dict) -> discord.TextChannel:
        channel = self._connected().get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise StickyError("The channel is not a text channel or no longer exists.")
        if missing := self.missing(channel, spec["style"] == "card"):
            raise StickyError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        return channel

    # ---------------------------------------------------------------- reading

    def _trouble(self, sticky: Sticky) -> str | None:
        if sticky.enabled and self.guild is not None:
            try:
                self._channel(sticky.channel_id, sticky.spec)
            except StickyError as error:
                return error.message
        return sticky.problem or None

    def overview(self) -> dict:
        guild = self.guild
        channels = [] if guild is None else [
            (category.name if category else "", channel)
            for category, channels in guild.by_category() for channel in channels
            if isinstance(channel, discord.TextChannel)
        ]
        order = {channel.id: position for position, (_, channel) in enumerate(channels)}
        names = {channel.id: channel.name for _, channel in channels}
        return {
            "connected": guild is not None, "server": guild.name if guild else None,
            "members": guild.member_count if guild else None,
            "stickies": [
                {"channel_id": str(sticky.channel_id), "channel": names.get(sticky.channel_id), "spec": sticky.spec,
                 "enabled": sticky.enabled, "excerpt": excerpt(sticky.spec), "problem": self._trouble(sticky)}
                for sticky in sorted(self.stickies.values(),
                                     key=lambda sticky: (order.get(sticky.channel_id, len(order)), sticky.channel_id))
            ],
            "channels": [{"id": str(channel.id), "name": channel.name, "category": category,
                          "missing": self.missing(channel)} for category, channel in channels],
            "limits": {"stickies": MAX_STICKIES, "title": MAX_TITLE, "address": MAX_ADDRESS, "text": MAX_TEXT,
                       "after": MAX_AFTER, "least_wait": MIN_WAIT, "wait": MAX_WAIT},
        }
