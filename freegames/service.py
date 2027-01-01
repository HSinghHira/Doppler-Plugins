"""Collects free games and posts them once a day. Commands and the page share this."""

import asyncio
import contextlib
import time
from datetime import UTC, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

import discord

from .errors import GamesError, SourceError
from .logos import Logos
from .messages import compose, grouped
from .sources import SOURCES, Game, merge
from .store import Store
from .stores import STORES
from .web import Web

TICK = 20
FRESH = 15 * 60          # How long an answer is used again.
PAUSE = 60               # The least time between two requests to the same website.
RETRY = 10 * 60
PATIENCE = 3             # After this many attempts, post what the working websites gave.
MOST_ATTEMPTS = 24       # Then wait for the next day.


def zone(name: str) -> tzinfo | None:
    if name.strip().upper() in ("", "UTC"):
        return UTC
    try:
        return ZoneInfo(name.strip())
    except (ValueError, OSError, LookupError):   # Also odd names, such as a folder's.
        return None


def next_time(clock: str, where: tzinfo, now: float) -> int:
    """The first moment after `now` at which a clock there shows that time."""
    hour, minute = map(int, clock.split(":"))
    day = datetime.fromtimestamp(now, where).date()
    while True:
        # Through the date, because days on which the clocks change are not 24 hours long.
        found = datetime(day.year, day.month, day.day, hour, minute, tzinfo=where).timestamp()
        if found > now:
            return int(found)
        day += timedelta(days=1)


class GamesService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.web = Web()
        self.logos = Logos(plugin.bot, plugin.log)
        self.stopping = False
        self.problem = ""                    # Why the last daily message did not work.
        self._attempts, self._retry_at = 0, 0.0
        self._found: dict[str, list[Game]] = {}
        self._errors: dict[str, str] = {}
        self._asked: dict[str, float] = {}
        self._checked = 0.0
        self._fetching, self._posting = asyncio.Lock(), asyncio.Lock()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._task: asyncio.Task | None = None

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="freegames-background")

    async def stop(self):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        await self.web.close()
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
            raise GamesError("The plugin is restarting. Try again in a moment.", 503)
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
            try:
                await self.busy(self.tick())
            except Exception:
                self.log.exception("The daily message failed.")
            await asyncio.sleep(TICK)

    # ------------------------------------------------------------- collecting

    async def collect(self, force: bool = False) -> list[Game]:
        """All free games of all stores. What went wrong is in `_errors`."""
        async with self._fetching:
            now = time.time()
            age = PAUSE if force else FRESH
            due = [name for name in SOURCES
                   if now - self._asked.get(name, 0) >= (PAUSE if name in self._errors else age)]
            await asyncio.gather(*(self._ask(name, now) for name in due))
            if due:
                self._checked = now
        games = merge([game for name in SOURCES for game in self._found.get(name, ())])
        return [game for game in games if game.ends is None or game.ends > now]

    async def _ask(self, name: str, now: float):
        self._asked[name] = now
        try:
            self._found[name] = await SOURCES[name](self.web, int(now))
            self._errors.pop(name, None)
            return
        except SourceError as error:
            self._errors[name] = error.message
        except Exception:
            self.log.exception("The answer from %s could not be read.", name)
            self._errors[name] = f"The answer from {name} could not be read."
        # Its games may be over by now.
        self._found.pop(name, None)

    async def enabled(self) -> set[str]:
        return {store for store in STORES if await self.settings.get(f"store_{store}")}

    async def wanted(self, games: list[Game]) -> list[Game]:
        stores, extras = await self.enabled(), await self.settings.get("extras")
        return [game for game in games if game.store in stores and (extras or not game.extra)]

    # --------------------------------------------------------------- schedule

    async def _due(self, now: float) -> int | None:
        """When the next message is due. Chosen anew whenever somebody changes the channel or the time."""
        channel_id = await self.settings.get("channel_id")
        where = zone(await self.settings.get("timezone"))
        if not channel_id or where is None:
            return None
        clock = await self._clock()
        plan = f"{channel_id} {clock} {where}"
        state = await self.store.state()
        if state.get("plan") != plan:
            due = next_time(clock, where, now)
            await self.store.remember(plan=plan, due=due)
            self._attempts, self._retry_at, self.problem = 0, 0.0, ""
            return due
        return int(state["due"])

    async def _clock(self) -> str:
        clock = await self.settings.get("time")
        return clock if clock in {f"{hour:02}:00" for hour in range(24)} else "17:00"

    async def tick(self, now: float | None = None):
        if self.guild is None:
            return
        now = time.time() if now is None else now
        async with self._posting:
            due = await self._due(now)
            if due is None or now < due or now < self._retry_at:
                return
            self._attempts += 1
            try:
                await self._daily(due, now)
            except Exception as error:
                expected = isinstance(error, GamesError)
                self.problem = error.message if expected else "Something went wrong. The details are in the bot's log."
                self._retry_at = now + RETRY
                if not expected:
                    self.log.exception("The daily message failed.")
                elif self._attempts == 1:
                    self.log.warning("The daily message could not be posted: %s", error.message)
                if self._attempts < MOST_ATTEMPTS:
                    return
                await self._advance(now)
            else:
                self.problem = ""
            self._attempts, self._retry_at = 0, 0.0

    async def _advance(self, now: float):
        where = zone(await self.settings.get("timezone")) or UTC
        await self.store.remember(due=next_time(await self._clock(), where, now))

    async def _daily(self, due: int, now: float):
        channel = self._channel(await self.settings.get("channel_id"))
        games = await self.wanted(await self.collect())
        if self._errors and (not games or self._attempts < PATIENCE):
            raise GamesError(" ".join(self._errors.values()), 502)
        posted = await self.store.posted()
        if await self.settings.get("only_new"):
            # Games that are still listed must not count as new after a month.
            await self.store.mark([game.id for game in games if game.id in posted], int(now))
            games = [game for game in games if game.id not in posted]
        # Before sending, so that trouble with the database cannot make the bot post again and again.
        await self._advance(now)
        if not games:
            return
        try:
            await self._send(channel, games, posted, now, notify=True)
        except GamesError:
            await self.store.remember(due=due)
            raise

    # ---------------------------------------------------------------- posting

    async def embed(self, games: list[Game], posted: set[str]) -> discord.Embed:
        # Before the first message everything would be new, which says nothing.
        new = {game.id for game in games} - posted if posted else set()
        return compose(
            games, new, await self.logos.get({game.store for game in games}),
            most=min(max(await self.settings.get("per_store"), 1), 20), picture=await self.settings.get("picture"),
            credit=any("gamerpower.com/" in game.url for game in games),
        )

    async def _send(self, channel, games: list[Game], posted: set[str], now: float, *, notify: bool):
        embed = await self.embed(games, posted)
        role_id = await self.settings.get("role_id") if notify else 0
        role = channel.guild.get_role(role_id) if role_id else None
        try:
            message = await channel.send(
                content=role.mention if role else None, embed=embed,
                allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=[role] if role else False),
            )
        except discord.Forbidden:
            raise GamesError(f"Discord does not let the bot post in #{channel.name}.", 403) from None
        except discord.HTTPException as error:
            raise GamesError(f"Discord did not take the message (error {error.status}).", 502) from None
        except (OSError, TimeoutError):
            raise GamesError("Discord could not be reached.", 502) from None
        state = await self.store.state()
        await self.store.remember(message=f"{channel.id} {message.id}", posted_at=int(now), count=len(games))
        await self.store.mark([game.id for game in games], int(now))
        if await self.settings.get("replace") and "message" in state:
            await self._delete(state["message"])

    async def _delete(self, place: str):
        channel_id, message_id = map(int, place.split())
        channel = self._connected().get_channel(channel_id)
        if isinstance(channel, discord.TextChannel):
            # Somebody may have deleted it, or taken the channel away from the bot.
            with contextlib.suppress(discord.HTTPException, OSError, TimeoutError):
                await channel.get_partial_message(message_id).delete()

    async def post(self) -> str:
        """Post today's games now, without notifying anybody. Returns the channel's name."""
        async with self._posting:
            channel_id = await self.settings.get("channel_id")
            if not channel_id:
                raise GamesError("Choose a channel in the settings first.")
            channel = self._channel(channel_id)
            games = await self.wanted(await self.collect())
            if not games:
                raise GamesError(self._nothing(), 502 if self._errors else 404)
            await self._send(channel, games, await self.store.posted(), time.time(), notify=False)
            return channel.name

    def _nothing(self) -> str:
        if self._errors:
            return " ".join(self._errors.values())
        return "No games are free in the chosen stores right now."

    async def show(self) -> discord.Embed:
        """Today's games for somebody who asks."""
        games = await self.wanted(await self.collect())
        if not games:
            raise GamesError(self._nothing(), 404)
        return await self.embed(games, await self.store.posted())

    # ---------------------------------------------------------------- Discord

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise GamesError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    def _channel(self, channel_id: int) -> discord.TextChannel:
        channel = self._connected().get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise GamesError("The channel is not a text channel or no longer exists. Choose another one.")
        permissions = channel.permissions_for(channel.guild.me)
        needed = (("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("embed_links", "Embed Links"))
        if missing := [name for key, name in needed if not getattr(permissions, key)]:
            raise GamesError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        return channel

    async def _trouble(self) -> list[str]:
        """What keeps the daily message from working, for the page."""
        found = []
        if zone(await self.settings.get("timezone")) is None:
            found.append("The time zone in the settings does not exist, so nothing is posted.")
        channel = None
        if channel_id := await self.settings.get("channel_id"):
            try:
                channel = self._channel(channel_id)
            except GamesError as error:
                found.append(error.message)
        else:
            found.append("Choose a channel in the settings. Nothing is posted until then.")
        if channel and (role_id := await self.settings.get("role_id")):
            role = channel.guild.get_role(role_id)
            if role is None:
                found.append("The role to notify no longer exists.")
            elif not role.mentionable and not channel.permissions_for(channel.guild.me).mention_everyone:
                found.append(f"Nobody is notified: make @{role.name} mentionable, or give the bot Mention Everyone.")
        if not await self.enabled():
            found.append("All stores are turned off.")
        if self.problem and self.problem not in found:
            found.append(f"The last daily message could not be posted: {self.problem}")
        return found

    async def overview(self, force: bool = False) -> dict:
        everything = await self.collect(force)
        games, stores = await self.wanted(everything), await self.enabled()
        extras, state = await self.settings.get("extras"), await self.store.state()
        posted = await self.store.posted()
        if (connected := self.guild is not None):
            due = await self._due(time.time())
        channel = self.guild.get_channel(await self.settings.get("channel_id")) if connected else None
        return {
            "connected": connected, "channel": channel.name if channel else None,
            "next_at": due if connected else None, "retrying": self._attempts > 0,
            "posted_at": int(state["posted_at"]) if "posted_at" in state else None,
            "checked_at": int(self._checked), "trouble": await self._trouble() if connected else [],
            "errors": list(self._errors.values()),
            "stores": [{
                "id": store, "name": shop.name, "enabled": store in stores,
                "count": sum(game.store == store and (extras or not game.extra) for game in everything),
            } for store, shop in STORES.items()],
            "games": [{
                "store": game.store, "title": game.title, "url": game.url, "worth": game.worth, "ends": game.ends,
                "extra": game.extra, "key": game.key, "where": game.where,
                "new": bool(posted) and game.id not in posted,
            } for group in self._ordered(games, posted) for game in group],
        }

    @staticmethod
    def _ordered(games, posted):
        return grouped(games, {game.id for game in games} - posted).values()

    async def turn(self, store, enabled):
        if not isinstance(store, str) or store not in STORES:
            raise GamesError("That store does not exist.")
        if not isinstance(enabled, bool):
            raise GamesError("'enabled' must be true or false.")
        await self.settings.set(f"store_{store}", enabled)
