"""Counting stars and keeping the highlights channel up to date. Events, commands and the page all end up here.

Discord reports each reaction without saying how many there are, so the message is read again. A single worker
does that, one message after the other, a moment after the first new reaction to it.
"""

import asyncio
import functools
import json
import random
import re
import time
from dataclasses import dataclass, replace
from datetime import timedelta

import discord

from . import messages
from .emojis import DEFAULT, emoji_key, read_emojis
from .errors import StarboardError
from .store import Blocked, Post, Store

DELAY = 1.5                 # Seconds to wait for more reactions to the same message.
MAX_WAITING = 5000
MAX_VOTERS = 500            # People read for each emoji. Further reactions are counted without looking who it was.
HEARTBEAT = 300
CATCH_UP_MESSAGES, CATCH_UP_POSTS, CATCH_UP_SECONDS = 200, 25, 86400
MAX_SCAN_DAYS, SCAN_MESSAGES = 365, 1000
MAX_IGNORED = 200
PAGE_SIZE, SHOWN_AUTHORS, SHOWN_BLOCKED = 25, 20, 50
_LINK = re.compile(r"https://(?:\w+\.)?discord(?:app)?\.com/channels/(\d{15,20})/(\d{15,20})/(\d{15,20})/?")
MESSAGE_TYPES = (
    discord.MessageType.default, discord.MessageType.reply, discord.MessageType.chat_input_command,
    discord.MessageType.context_menu_command,
)


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise StarboardError("Starboard is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


def message_link(guild_id: int, channel_id: int, message_id: int) -> str:
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"


def hidden_from(place, board):
    """A role or member that sees `board` but not `place`, or None when what is said there may be shown."""
    if isinstance(place, discord.Thread):
        place = place.parent
    people = [role for role in board.guild.roles if not role.is_bot_managed()]
    people += [who for who in board.overwrites if isinstance(who, discord.Member) and not who.bot]
    return next((
        who for who in people
        if board.permissions_for(who).view_channel and not place.permissions_for(who).view_channel
    ), None)


@dataclass
class Waiting:
    """A message that has to be looked at."""

    channel_id: int
    due: float
    any_age: bool = False
    scanned: bool = False


class StarboardService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.store = Store(plugin.ctx.db)
        self.stopping = False
        self.failure: str | None = None     # Discord's last refusal, for the page.
        self.scan = {"running": False, "done": 0, "total": 0, "found": 0, "posted": 0}
        self._waiting: dict[int, Waiting] = {}
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()         # Held while a repost is made, changed or taken down.
        self._worker: asyncio.Task | None = None
        self._readers: dict[str, asyncio.Task] = {}
        self._alive = 0                     # When the bot last knew about every star.
        self._connected = True
        self._caught_up = False
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()

    async def start(self):
        await self.store.migrate()
        self._alive = await self.store.alive()

    def begin(self):
        self._worker = asyncio.create_task(self._work())
        self._read("catch up", self._catch_up())

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        # These only read, so they can stop anywhere.
        readers = [*self._readers.values()]
        for task in readers:
            task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a message was still being handled.")
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)

    def _read(self, name: str, work):
        self._readers[name] = asyncio.create_task(work)

    def _note_failure(self, message: str):
        """Keep a problem for the page, and log it once rather than for every message."""
        if message != self.failure:
            self.log.warning("%s", message)
        self.failure = message

    # ------------------------------------------------------------------ setup

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise StarboardError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    async def config(self) -> dict:
        """The settings, brought back into range: neither Doppler's form nor set() checks them."""
        config = await self.settings.all()
        for setting in self.settings.schema:
            if setting.max is not None:
                config[setting.key] = min(max(config[setting.key], setting.min), setting.max)
        config["emoji_problem"] = None
        try:
            config["emojis"] = read_emojis(config["emojis"], self.guild.emojis if self.guild else ())
        except StarboardError as error:
            config["emojis"], config["emoji_problem"] = [DEFAULT], f"{error.message} Until then, {DEFAULT} counts."
        config["keys"] = {emoji_key(emoji) for emoji in config["emojis"]}
        try:
            config["ignored"] = {int(value) for value in json.loads(config["ignored"])}
        except (ValueError, TypeError):
            config["ignored"] = set()
        return config

    @staticmethod
    def _board(guild, config: dict) -> discord.TextChannel | None:
        channel = guild.get_channel(config["channel_id"]) if guild and config["channel_id"] else None
        return channel if isinstance(channel, discord.TextChannel) else None

    def _require_board(self, config: dict) -> discord.TextChannel:
        board = self._board(self._require_guild(), config)
        if board is None:
            raise StarboardError("Choose the highlights channel in the plugin's settings first.")
        return board

    def problems(self, guild, config: dict) -> list[str]:
        if not config["channel_id"]:
            return ["Choose the highlights channel in the settings. Until then, nothing is reposted."]
        board = self._board(guild, config)
        if board is None:
            return ["The highlights channel no longer exists or is not a normal text channel. Choose another one."]
        found = [config["emoji_problem"]] if config["emoji_problem"] else []
        permissions = board.permissions_for(guild.me)
        missing = [name for key, name in (
            ("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("embed_links", "Embed Links"),
            ("read_message_history", "Read Message History"),
        ) if not getattr(permissions, key)]
        if missing:
            found.append(f"The bot is missing {', '.join(missing)} in #{board.name}.")
        elif self.failure:
            found.append(self.failure)
        return found

    # -------------------------------------------------------- what may be shown

    @staticmethod
    def _barrier(place, board, config: dict) -> str | None:
        """Why messages in this channel must not be shown in the highlights channel, whoever asks."""
        if isinstance(place, discord.Thread) and (place.is_private() or place.parent is None):
            return "it is in a private thread"
        if place.is_nsfw() and not board.is_nsfw():
            return f"its channel is age-restricted, and #{board.name} is not"
        if not config["private"] and (who := hidden_from(place, board)) is not None:
            if isinstance(who, discord.Role):
                name = "@everyone" if who.is_default() else f"@{who.name}"
            else:
                name = who.display_name
            return f"{name} can see #{board.name}, but not its channel"
        return None

    @staticmethod
    def _ignored(place, config: dict) -> bool:
        around = {place.id, getattr(place, "parent_id", None), getattr(place, "category_id", None)}
        return bool(around & config["ignored"])

    @staticmethod
    def _places(guild) -> list:
        """Every channel and open thread that has messages of its own."""
        kinds = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel)
        return [
            *(channel for _, inside in guild.by_category() for channel in inside if isinstance(channel, kinds)),
            *guild.threads,
        ]

    @staticmethod
    def _readable(place) -> bool:
        permissions = place.permissions_for(place.guild.me)
        return permissions.view_channel and permissions.read_message_history

    def left_out(self, guild, config: dict) -> list[dict]:
        """The channels whose messages are never reposted, and why."""
        board = self._board(guild, config)
        if board is None:
            return []
        found = []
        for place in self._places(guild):
            if place.id == board.id or isinstance(place, discord.Thread):
                continue
            if self._ignored(place, config):
                reason = "it is ignored"
            elif not self._readable(place):
                reason = "the bot cannot read it"
            else:
                reason = self._barrier(place, board, config)
            if reason:
                found.append({"name": place.name, "reason": reason.replace("its channel", "this channel")})
        return found

    @staticmethod
    def _hides(guild, author_id: int, config: dict) -> bool:
        """Whether the author does not want to appear."""
        member = guild.get_member(author_id)
        return bool(config["hidden_role_id"] and member
                    and any(role.id == config["hidden_role_id"] for role in member.roles))

    # ------------------------------------------------------------------ events

    def _enqueue(self, message_id: int, channel_id: int, any_age: bool = False, scanned: bool = False):
        old = self._waiting.get(message_id)
        if old is not None:
            old.any_age, old.scanned = old.any_age or any_age, old.scanned or scanned
        elif len(self._waiting) < MAX_WAITING:
            self._waiting[message_id] = Waiting(channel_id, time.monotonic() + DELAY, any_age, scanned)
            self._wake.set()

    @operation
    async def reacted(self, channel_id: int, message_id: int, emoji: str | None = None):
        """The reactions of a message changed. Without an emoji, several went away at once."""
        config = await self.config()
        if emoji is not None and emoji_key(emoji) not in config["keys"]:
            return
        # Stars on the repost count for the original.
        if post := await self.store.by_post(message_id):
            self._enqueue(post.message_id, post.channel_id)
        elif channel_id != config["channel_id"]:
            self._enqueue(message_id, channel_id)

    @operation
    async def edited(self, message_id: int):
        if post := await self.store.post(message_id):
            self._enqueue(post.message_id, post.channel_id)

    @operation
    async def deleted(self, message_ids):
        """Originals take their repost with them. A repost that staff deleted does not come back."""
        config = await self.config()
        for message_id in message_ids:
            # With the lock, a repost that is just being made is not missed.
            async with self._lock:
                await self.store.unblock(message_id)
                if post := await self.store.post(message_id):
                    if not config["keep_deleted"]:
                        await self._take_down(post)
                elif post := await self.store.by_post(message_id):
                    await self.store.block(post)
                    await self.store.delete_post(post.message_id)

    # ------------------------------------------------------------------ worker

    async def _work(self):
        await self.bot.wait_until_ready()
        while not self.stopping:
            try:
                await self._work_once()
            except StarboardError as error:
                if not self.stopping:
                    self.log.info("A message could not be handled: %s", error.message)
            except Exception:
                self.log.exception("A message could not be handled.")

    async def _work_once(self):
        if not self._waiting:
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), HEARTBEAT)
            except TimeoutError:
                await self._heartbeat()
            return
        message_id, waiting = next(iter(self._waiting.items()))
        if (rest := waiting.due - time.monotonic()) > 0:
            await asyncio.sleep(rest)
        del self._waiting[message_id]
        await self._handle(message_id, waiting)

    @operation
    async def _heartbeat(self):
        """Remember when the bot last knew about every star, for catching up after a restart."""
        if self._connected and self._caught_up:
            self._alive = int(time.time())
            await self.store.save_alive(self._alive)

    @operation
    async def _handle(self, message_id: int, waiting: Waiting):
        async with self._lock:
            posted = await self._check(message_id, waiting.channel_id, any_age=waiting.any_age)
        if waiting.scanned and posted:
            self.scan["posted"] += 1

    async def _place(self, channel_id: int):
        guild = self._require_guild()
        place = guild.get_channel(channel_id) or guild.get_thread(channel_id)
        if place is None:
            try:
                place = await self.bot.fetch_channel(channel_id)  # An archived thread.
            except (discord.NotFound, discord.Forbidden):
                return None
        return place if getattr(place, "guild", None) == guild and hasattr(place, "fetch_message") else None

    async def _check(self, message_id: int, channel_id: int, any_age: bool = False, chosen: bool = False) -> bool:
        """Bring the highlights channel in line with one message. Returns whether it was newly posted.

        For a message that staff chose, anything in the way is raised as an error.
        """
        guild, config = self._require_guild(), await self.config()
        post = await self.store.post(message_id)
        if post and guild.get_channel(post.board_id) is None:
            await self.store.delete_post(message_id)  # The old highlights channel was deleted, with everything in it.
            post = None
        home = guild.get_channel(post.board_id) if post else self._board(guild, config)
        if home is None or (not chosen and await self.store.blocked(message_id)):
            return False

        place = await self._place(channel_id)
        if place is None:
            if chosen:
                raise StarboardError("The bot cannot see the channel of that message.")
            return False  # The channel was deleted. Its highlights stay.
        try:
            message = await place.fetch_message(message_id)
        except discord.NotFound:
            if chosen:
                raise StarboardError("That message does not exist any more.", 404) from None
            if post and not config["keep_deleted"]:
                await self._take_down(post)
            return False
        except discord.Forbidden:
            if chosen:
                raise StarboardError("The bot cannot read that message. It needs View Channel and "
                                     "Read Message History there.") from None
            return False

        barrier = self._barrier(place, home, config)
        if barrier is None and self._hides(guild, message.author.id, config):
            barrier = "its author does not want to appear"
        if barrier:
            if chosen:
                raise StarboardError(f"That message cannot be shown: {barrier}.")
            if post:
                await self._take_down(post)
            return False

        if post is None:
            return await self._consider(message, place, home, config, any_age, chosen)
        await self._update(message, post, home, config, chosen or post.chosen)
        return False

    async def _consider(self, message, place, board, config: dict, any_age: bool, chosen: bool) -> bool:
        if message.type not in MESSAGE_TYPES:
            if chosen:
                raise StarboardError("That is not a message somebody wrote.")
            return False
        if not chosen:
            limit = config["max_days"]
            too_old = limit and message.created_at < discord.utils.utcnow() - timedelta(days=limit)
            if (message.author.bot and not config["bots"]) or self._ignored(place, config) \
                    or (too_old and not any_age) or self._reactions(message, config) < config["threshold"]:
                return False
        stars = await self._stars(message, None, config)
        if stars < config["threshold"] and not chosen:
            return False
        try:
            sent = await board.send(
                messages.header(stars, config["emojis"][0], config["threshold"], place.id),
                embeds=messages.embeds(message, stars, config["threshold"]), view=messages.link(message.jump_url),
                allowed_mentions=messages.NO_MENTIONS,
            )
        except discord.HTTPException as error:
            self._refused(error, f"post in #{board.name}")
            if chosen:
                raise StarboardError(self.failure, 502) from error
            return False
        self.failure = None
        await self.store.save_post(Post(
            message.id, place.id, message.author.id, board.id, sent.id, stars, chosen, messages.excerpt(message),
        ))
        await self.store.unblock(message.id)
        return True

    async def _update(self, message, post: Post, board, config: dict, chosen: bool):
        try:
            repost = await board.fetch_message(post.post_id)
        except discord.NotFound:
            # Staff deleted it while the bot was away.
            await self.store.block(post)
            await self.store.delete_post(post.message_id)
            return
        except discord.HTTPException as error:
            self._refused(error, f"read its own message in #{board.name}")
            return
        stars = await self._stars(message, repost, config)
        if not chosen and (stars == 0 or (config["drop"] and stars < config["threshold"])):
            await self._take_down(post)
            return
        content = messages.header(stars, config["emojis"][0], config["threshold"], post.channel_id)
        embeds = messages.embeds(message, stars, config["threshold"])
        if not messages.same(repost, content, embeds):
            try:
                await repost.edit(content=content, embeds=embeds, allowed_mentions=messages.NO_MENTIONS)
            except discord.HTTPException as error:
                self._refused(error, f"edit its own message in #{board.name}")
                return
        self.failure = None
        await self.store.save_post(replace(post, stars=stars, chosen=chosen, excerpt=messages.excerpt(message)))

    def _refused(self, error: discord.HTTPException, what: str):
        why = "Check its permissions there." if isinstance(error, discord.Forbidden) else \
            f"Error {error.status}, code {error.code}."
        self._note_failure(f"Discord did not let the bot {what}. {why}")

    async def _take_down(self, post: Post) -> bool:
        """Delete a repost. First in the database, so that the event for it finds nothing."""
        board = self._require_guild().get_channel(post.board_id)
        await self.store.delete_post(post.message_id)
        if board is None:
            return True
        try:
            await board.get_partial_message(post.post_id).delete()
        except discord.NotFound:
            pass
        except discord.HTTPException as error:
            await self.store.save_post(post)
            self._refused(error, f"delete its own message in #{board.name}")
            return False
        return True

    # --------------------------------------------------------------- counting

    @staticmethod
    def _matching(message, config: dict) -> list[discord.Reaction]:
        return [reaction for reaction in message.reactions if emoji_key(str(reaction.emoji)) in config["keys"]]

    def _reactions(self, message, config: dict) -> int:
        """At most this many people starred the message. Costs no request."""
        return sum(reaction.count for reaction in self._matching(message, config))

    async def _stars(self, message, repost, config: dict) -> int:
        """How many different people starred a message or its repost, without bots and the author."""
        people, further = set(), 0
        for copy in filter(None, (message, repost)):
            for reaction in self._matching(copy, config):
                burst = reaction.burst_count
                for kind, count in (
                    (discord.ReactionType.normal, reaction.count - burst), (discord.ReactionType.burst, burst),
                ):
                    seen = 0
                    if count > 0:
                        async for user in reaction.users(limit=MAX_VOTERS, type=kind):
                            seen += 1
                            if not user.bot and (config["self_stars"] or user.id != message.author.id):
                                people.add(user.id)
                    if seen >= MAX_VOTERS:
                        further += max(0, count - seen)
        return len(people) + further

    # ------------------------------------------------------------- catching up

    def disconnected(self):
        """Stars may be missed from now on."""
        self._connected = False

    def resumed(self):
        """Discord sent everything that was missed."""
        self._connected = True

    def reconnected(self):
        """Discord did not send what was missed."""
        self._connected = True
        if not self.stopping and self._readers["catch up"].done():
            self._caught_up = False
            self._read("catch up", self._catch_up())

    async def _catch_up(self):
        # setup() runs before the login on a normal start, so wait here and not there.
        await self.bot.wait_until_ready()
        try:
            if self._alive:
                for post in await self.store.posts(limit=CATCH_UP_POSTS):
                    self._enqueue(post.message_id, post.channel_id)
                since = discord.utils.utcnow() - timedelta(seconds=time.time() - self._alive + CATCH_UP_SECONDS)
                await self._collect(since, CATCH_UP_MESSAGES)
            self._caught_up = True
            await self._heartbeat()
        except StarboardError:
            pass  # The plugin is stopping.
        except Exception:
            self.log.exception("Could not look for stars given while the bot was away.")

    async def _collect(self, since, limit: int, scan: dict | None = None):
        """Line up the messages that have enough reactions, oldest first."""
        guild, config = self._require_guild(), await self.config()
        board = self._board(guild, config)
        if board is None:
            return
        places = [
            place for place in self._places(guild)
            if place.id != board.id and not self._ignored(place, config) and self._readable(place)
            and not self._barrier(place, board, config)
        ]
        if scan is not None:
            scan["total"] = len(places)
        found = {}
        for place in places:
            try:
                async for message in place.history(limit=limit, after=since, oldest_first=False):
                    if self._reactions(message, config) >= config["threshold"] \
                            and await self.store.post(message.id) is None:
                        found[message.id] = place.id
            except discord.HTTPException as error:
                self.log.warning("The messages in #%s could not be read (%s).", place.name, type(error).__name__)
            if scan is not None:
                scan["done"] += 1
        for message_id in sorted(found):
            self._enqueue(message_id, found[message_id], any_age=scan is not None, scanned=scan is not None)
        if scan is not None:
            scan["found"] = len(found)

    @operation
    async def start_scan(self, days) -> dict:
        """Look for messages that became popular before the plugin was here."""
        if type(days) is not int or not 1 <= days <= MAX_SCAN_DAYS:
            raise StarboardError(f"The number of days must be between 1 and {MAX_SCAN_DAYS}.")
        self._require_board(await self.config())
        if self.scanning()["running"]:
            raise StarboardError("A search is still running.", 409)
        self.scan = {"running": True, "done": 0, "total": 0, "found": 0, "posted": 0}
        self._read("scan", self._scan(days))
        return self.scanning()

    async def _scan(self, days: int):
        try:
            await self._collect(discord.utils.utcnow() - timedelta(days=days), SCAN_MESSAGES, self.scan)
        except Exception:
            self.log.exception("The search for popular messages failed.")
            self._note_failure("The search for popular messages failed. The details are in the bot's log.")
        finally:
            self.scan["running"] = False

    def scanning(self) -> dict:
        left = sum(waiting.scanned for waiting in self._waiting.values())
        return {**self.scan, "running": self.scan["running"] or left > 0, "left": left}

    # ------------------------------------------------------------------- staff

    def _read_link(self, text) -> tuple[int, int]:
        match = _LINK.fullmatch(text.strip()) if isinstance(text, str) else None
        if match is None:
            raise StarboardError("That is not a link to a message. Right-click the message and choose "
                                 "Copy Message Link.")
        guild_id, channel_id, message_id = map(int, match.groups())
        if guild_id != self._require_guild().id:
            raise StarboardError("That message is on another server.")
        if max(channel_id, message_id) >= 2**63:
            raise StarboardError("That message does not exist.", 404)
        return channel_id, message_id

    @operation
    async def add(self, text, member=None) -> bool:
        """Show a message whatever its stars. Returns False when it was there already."""
        self._require_board(await self.config())
        channel_id, message_id = self._read_link(text)
        if member is not None:
            # Staff cannot use this to read channels they have no access to.
            place = await self._place(channel_id)
            permissions = place.permissions_for(member) if place else discord.Permissions.none()
            if not permissions.view_channel or not permissions.read_message_history:
                raise StarboardError("You cannot see that message.")
        async with self._lock:
            if await self.store.by_post(message_id):
                raise StarboardError("That is a repost. Use the link of the original message.")
            return await self._check(message_id, channel_id, chosen=True)

    @operation
    async def remove(self, message_id: int):
        """Take a message down for good."""
        async with self._lock:
            post = await self.store.post(message_id) or await self.store.by_post(message_id)
            if post is None:
                raise StarboardError("That message is not in the highlights channel.", 404)
            if not await self._take_down(post):
                raise StarboardError(self.failure, 502)
            await self.store.block(post)

    async def remove_link(self, text):
        await self.remove(self._read_link(text)[1])

    @operation
    async def allow(self, message_id: int):
        """Let a message that was taken down come back, if it has enough stars."""
        blocked = await self.store.blocked(message_id)
        if blocked is None:
            raise StarboardError("That message is not on the list any more.", 404)
        await self.store.unblock(message_id)
        self._enqueue(message_id, blocked.channel_id, any_age=True)

    @operation
    async def set_ignored(self, values):
        """Replace the list of ignored channels and categories."""
        guild, old = self._require_guild(), (await self.config())["ignored"]
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise StarboardError("'channels' must be a list of IDs.")
        known = {str(channel_id): channel_id for channel_id in {*old, *(channel.id for channel in guild.channels)}}
        if any(value not in known for value in values):
            raise StarboardError("One of those channels does not exist any more.")
        await self._save_ignored({known[value] for value in values})

    @operation
    async def ignore(self, channel, ignored: bool) -> bool:
        """Returns whether the channel is ignored now, which it also is together with its category."""
        old = (await self.config())["ignored"]
        new = old | {channel.id} if ignored else old - {channel.id}
        await self._save_ignored(new)
        return self._ignored(channel, {"ignored": new})

    async def _save_ignored(self, ids: set[int]):
        if len(ids) > MAX_IGNORED:
            raise StarboardError(f"There can be at most {MAX_IGNORED} ignored channels. Ignore a category instead.")
        await self.settings.set("ignored", json.dumps(sorted(ids)))

    # ----------------------------------------------------------------- looking

    @staticmethod
    def _name(guild, user_id: int) -> str:
        member = guild.get_member(user_id)
        return member.display_name if member else "Former member"

    def _describe(self, guild, entry: Post | Blocked) -> dict:
        place = guild.get_channel(entry.channel_id) or guild.get_thread(entry.channel_id)
        return {
            "id": str(entry.message_id), "name": self._name(guild, entry.author_id),
            "channel": place.name if place else None,
            "at": discord.utils.snowflake_time(entry.message_id).isoformat(),
            "link": message_link(guild.id, entry.channel_id, entry.message_id),
        }

    def _describe_post(self, guild, post: Post) -> dict:
        return {**self._describe(guild, post), "stars": post.stars, "chosen": post.chosen, "excerpt": post.excerpt,
                "repost": message_link(guild.id, post.board_id, post.post_id)}

    async def _authors(self, guild) -> list[dict]:
        return [
            {"rank": rank, "name": self._name(guild, user_id), "stars": stars, "posts": number}
            for rank, (user_id, stars, number) in enumerate(await self.store.authors(SHOWN_AUTHORS), start=1)
        ]

    async def _visible(self, member, order: str) -> list[dict]:
        """The reposts in channels that this member can see."""
        guild = member.guild
        boards = {channel.id for channel in guild.channels if channel.permissions_for(member).view_channel}
        return [self._describe_post(guild, post) for post in await self.store.posts(order) if post.board_id in boards]

    @operation
    async def best(self, member) -> tuple[list[dict], list[dict]]:
        """The top messages and authors."""
        top = (await self._visible(member, "top"))[:5]
        return top, await self._authors(member.guild) if top else []

    @operation
    async def surprise(self, member) -> dict | None:
        posts = await self._visible(member, "new")
        return random.choice(posts) if posts else None  # noqa: S311

    async def is_open(self, channel) -> bool:
        """Whether everybody in this channel may see what is in the highlights channel."""
        board = self._board(self.guild, await self.config())
        audience = channel.parent if isinstance(channel, discord.Thread) else channel
        return board is not None and audience is not None and hidden_from(board, audience) is None

    @operation
    async def posts(self, order, offset) -> dict:
        if order not in ("new", "top") or not re.fullmatch(r"[0-9]{1,9}", offset):
            raise StarboardError("The list cannot be sorted like that.")
        guild = self._require_guild()
        return {
            "total": (await self.store.totals())[0],
            "posts": [self._describe_post(guild, post)
                      for post in await self.store.posts(order, PAGE_SIZE, int(offset))],
        }

    @operation
    async def overview(self) -> dict:
        guild = self.guild
        if guild is None:
            return {"connected": False}
        config = await self.config()
        board = self._board(guild, config)
        number, stars, authors = await self.store.totals()
        return {
            "connected": True,
            "channel": board.name if board else None,
            "problems": self.problems(guild, config),
            # A custom emoji is a picture that only Discord shows, so give the page its name.
            "emoji": re.sub(r"<a?(:\w+:)\d+>", r"\1", config["emojis"][0]),
            "threshold": config["threshold"],
            "total": number, "stars": stars, "authors": authors,
            "members": await self._authors(guild),
            "blocked": [self._describe(guild, entry) for entry in await self.store.all_blocked(SHOWN_BLOCKED)],
            "scan": self.scanning(),
            "limits": {"days": MAX_SCAN_DAYS},
        }

    @operation
    async def channels(self) -> dict:
        """Which channels are ignored or left out, and which could be ignored."""
        guild, config = self.guild, await self.config()
        known = []
        for category, inside in guild.by_category() if guild else ():
            if category is not None:
                known.append({"id": str(category.id), "name": f"{category.name} (whole category)"})
            known += [{"id": str(channel.id), "name": f"#{channel.name}"} for channel in inside]
        return {
            "connected": guild is not None, "known": known, "ignored": [str(i) for i in sorted(config["ignored"])],
            "left_out": self.left_out(guild, config) if guild else [],
        }
