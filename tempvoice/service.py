"""Creates, controls and deletes temporary channels. Events, buttons, commands and the page end up here."""

import asyncio
import contextlib
import functools
import math
import time
from collections import deque
from dataclasses import replace

import discord

from .access import SPEAK, can_enter, keep, lost, member_can_enter, overwrites, rules_of, usable_bits
from .errors import VoiceError
from .names import MAX_NAME, MAX_STATUS, allowed, compose, forbidden_words, tidy
from .store import Hub, Profile, Room, Store

VERIFIER_ID = "verifier"
OFFICIAL_ID = "voice"     # Doppler's own plugin for this. Both can run, but not for the same channel.
MAX_HUBS = 20
MAX_PEOPLE = 25         # On each of a channel's lists.
MAX_TEMPLATE = 80
MAX_LIMIT = 99          # Discord's own.
MIN_BITRATE, MAX_BITRATE = 8, 384
MOST_ROOMS = 50
MOST_IN_CATEGORY = 50
PATIENCE = 20           # Seconds. discord.py would wait minutes for a rate limit to pass.
RENAMES, RENAME_SECONDS = 2, 600    # Discord's limit for new names of a channel.
ARRIVAL_SECONDS = 10    # How long a new owner may take to show up in their channel.
RETRY_SECONDS = 300
NOTE_SECONDS = 20
SOURCES = ("hub", "category")

NEEDED = (
    ("view_channel", "View Channel"), ("connect", "Connect"), ("manage_channels", "Manage Channels"),
    ("manage_roles", "Manage Roles"), ("move_members", "Move Members"),
)
FOR_PANEL = (
    ("send_messages", "Send Messages"), ("embed_links", "Embed Links"),
    ("read_message_history", "Read Message History"),
)


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise VoiceError("Temp Voice Channels is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


def now() -> int:
    return int(time.time())


def duration(seconds: int) -> str:
    """Such as "2 min" or "1 h 5 min"."""
    if seconds < 60:
        return f"{max(seconds, 1)} s"
    hours, minutes = divmod(-(-seconds // 60), 60)
    return " ".join(part for part in (f"{hours} h" if hours else "", f"{minutes} min" if minutes else "") if part)


def plain(name: str) -> str:
    """A name that cannot format text or turn into a link."""
    return discord.utils.escape_markdown(" ".join(name.split()), ignore_links=False).replace("/", "/\u200b")


def _without(people: tuple[int, ...], user_id: int) -> tuple[int, ...]:
    return tuple(person for person in people if person != user_id)


def _with(people: tuple[int, ...], user_id: int) -> tuple[int, ...]:
    return (*_without(people, user_id), user_id)


def occupants(channel) -> list[discord.Member]:
    """The people inside. Bots do not keep a channel alive."""
    return [member for member in channel.members if not member.bot]


def missing(place, me, wanted) -> list[str]:
    """Permissions the bot lacks. It needs them in its roles, too: Discord only lets it pass on those."""
    here, everywhere = place.permissions_for(me) if place else me.guild_permissions, me.guild_permissions
    return [name for key, name in wanted if not (getattr(here, key) and getattr(everywhere, key))]


class VoiceService:
    make_panel_view = None      # Set by the plugin, because views.py needs this file.
    make_panel_embed = None
    make_controls = None

    def __init__(self, plugin):
        self.bot, self.log, self.settings = plugin.bot, plugin.log, plugin.settings
        self.store = Store(plugin.ctx.db)
        self.hubs: dict[int, Hub] = {}
        self.rooms: dict[int, Room] = {}
        self.failure: str | None = None     # Discord's last refusal, for the page.
        self.stopping = False
        self._creating = asyncio.Lock()
        self._locks: dict[int, asyncio.Lock] = {}
        self._timers: dict[int, asyncio.Task] = {}
        self._tasks: set[asyncio.Task] = set()
        self._order: dict[int, list[int]] = {}      # Who has been in a channel the longest.
        self._renames: dict[int, deque] = {}
        self._shown: dict[int, tuple] = {}          # What a control panel says already.
        self._last_created: dict[int, float] = {}
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()

    async def start(self):
        await self.store.migrate()
        self.hubs = {hub.channel_id: hub for hub in await self.store.hubs()}
        self.rooms = {room.channel_id: room for room in await self.store.rooms()}

    def begin(self):
        self._spawn(self._first_look())

    def _spawn(self, work) -> asyncio.Task:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        for task in self._timers.values():
            task.cancel()
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a channel was still being changed.")
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _first_look(self):
        # setup() runs before the login on a normal start, so wait here and not there.
        await self.bot.wait_until_ready()
        with contextlib.suppress(VoiceError):   # The plugin is stopping.
            await self.look()

    @operation
    async def look(self):
        """Catch up with everything that happened while the bot was away."""
        guild = self.guild
        if guild is None or guild.unavailable:
            return
        for room_id in list(self.rooms):
            try:
                await self._check(room_id)
            except Exception:
                self.log.exception("Could not check a temporary channel.")
        for hub_id in list(self.hubs):
            if (channel := self._hub_channel(guild, hub_id)) is None:
                continue
            for member in occupants(channel):
                await self._create(member, self.hubs[hub_id])

    # ---------------------------------------------------------------- basics

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise VoiceError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    async def config(self) -> dict:
        """The settings, brought back into range: neither Doppler's form nor set() checks them."""
        config = await self.settings.all()
        for setting in self.settings.schema:
            value = config[setting.key]
            if setting.choices and value not in [choice for choice, _ in setting.choices]:
                config[setting.key] = setting.default
            elif setting.max is not None:
                config[setting.key] = min(max(value, setting.min), setting.max)
        for key in ("staff_role_id", "denied_role_id"):
            if self.guild and config[key] == self.guild.id:
                config[key] = 0     # @everyone, which would open every channel, or nobody could create one.
        return config

    @staticmethod
    def _hub_channel(guild, hub_id: int) -> discord.VoiceChannel | None:
        channel = guild.get_channel(hub_id)
        return channel if isinstance(channel, discord.VoiceChannel) else None

    def _lock(self, room_id: int) -> asyncio.Lock:
        return self._locks.setdefault(room_id, asyncio.Lock())

    def _note_failure(self, message: str):
        """Keep a problem for the page, and log it once rather than every time."""
        if message != self.failure:
            self.log.warning("%s", message)
        self.failure = message

    async def _ask(self, work, place=None):
        """Wait for Discord, but not for ever, and explain what it refuses."""
        try:
            return await asyncio.wait_for(work, PATIENCE)
        except TimeoutError:
            raise VoiceError("Discord is taking too long. Try again in a few minutes.", 503) from None
        except discord.NotFound:
            raise VoiceError("That no longer exists in Discord.", 404) from None
        except discord.Forbidden:
            names = missing(place, self.guild.me, NEEDED) if self.guild else []
            hint = f" It is missing: {', '.join(names)}." if names else " Check its permissions."
            raise VoiceError(f"Discord does not allow the bot to do that.{hint}", 403) from None
        except discord.HTTPException as error:
            self.log.warning("Discord refused a change: %s", error)
            raise VoiceError("Discord refused that. Try something else, or again later.", 502) from None

    async def _quietly(self, work) -> bool:
        """For messages and the like, which nothing depends on."""
        try:
            await asyncio.wait_for(work, PATIENCE)
        except (TimeoutError, discord.HTTPException):
            return False
        return True

    async def _report(self, text: str):
        channel_id = (await self.config())["log_channel_id"]
        channel = self.guild.get_channel(channel_id) if self.guild and channel_id else None
        if isinstance(channel, discord.TextChannel):
            await self._quietly(channel.send(text[:2000], allowed_mentions=discord.AllowedMentions.none()))

    async def _tell(self, channel, text: str):
        await self._quietly(channel.send(text, allowed_mentions=discord.AllowedMentions.none()))

    def name_of(self, user_id: int) -> str:
        member = self.guild.get_member(user_id) if self.guild else None
        return member.display_name if member else "Former member"

    async def _save(self, room: Room, **changes) -> Room:
        new = replace(room, **changes)
        if new != room:
            await self.store.save(new)
            self.rooms[room.channel_id] = new
        return new

    # --------------------------------------------------------------- creating

    def owned_by(self, user_id: int) -> Room | None:
        return next((room for room in self.rooms.values() if room.owner_id == user_id), None)

    async def _refuse(self, member, channel, text: str):
        """Say why there is no channel, where the member is looking, and free the creator channel."""
        await self._quietly(channel.send(
            f"{member.mention} {text}", delete_after=NOTE_SECONDS, allowed_mentions=discord.AllowedMentions(
                everyone=False, roles=False, users=[member]),
        ))
        if member.voice and member.voice.channel == channel:
            await self._quietly(member.move_to(None, reason="No temporary channel could be created"))

    async def _create(self, member, hub: Hub):
        """Give a member who is in the creator channel a channel of their own."""
        async with self._creating:
            guild = self.guild
            source = self._hub_channel(guild, hub.channel_id) if guild else None
            if source is None or not member.voice or member.voice.channel != source:
                return      # Gone again in the meantime.
            try:
                if room := self.owned_by(member.id):
                    own = guild.get_channel(room.channel_id)
                    if own is not None:
                        await self._ask(member.move_to(own, reason="Back to their own channel"), own)
                        return
                    await self._forget(room)
                config = await self.config()
                self._check_may_create(member, hub, config)
                room = await self._make(member, hub, source, config)
            except VoiceError as error:
                self._note_failure(f"A temporary channel could not be created. {error.message}")
                await self._refuse(member, source, f"❌ {error.message}")
                return
            except _Refusal as refusal:
                await self._refuse(member, source, str(refusal))
                return
            except Exception:
                self.log.exception("A temporary channel could not be created.")
                await self._refuse(member, source, "❌ Something went wrong. Please tell the staff.")
                return
        if room is not None:
            self.failure = None
            channel = guild.get_channel(room.channel_id)
            name = plain(channel.name) if channel else "a channel"
            await self._report(f"🎙️ **{plain(member.display_name)}** created **{name}**.")

    def _check_may_create(self, member, hub: Hub, config: dict):
        role_ids = {role.id for role in member.roles}
        if config["denied_role_id"] in role_ids:
            raise _Refusal("🚫 You may not create voice channels.")
        if hub.role_id and hub.role_id not in role_ids:
            role = member.guild.get_role(hub.role_id)
            raise _Refusal(f"🔒 You need the role **{plain(role.name)}** to create a voice channel here." if role
                           else "🔒 The role for this channel no longer exists. Please tell the staff.")
        if hub.most and sum(room.hub_id == hub.channel_id for room in self.rooms.values()) >= hub.most:
            raise _Refusal("⏳ All voice channels are taken right now. Try again when one is free.")
        wait = self._last_created.get(member.id, -1e9) + config["cooldown"] - time.monotonic()
        if wait > 0:
            raise _Refusal(f"⏳ You just created a channel. Try again in {duration(math.ceil(wait))}.")

    def _place(self, guild, hub: Hub, source) -> discord.CategoryChannel | None:
        if not hub.category_id:
            return source.category
        category = guild.get_channel(hub.category_id)
        if not isinstance(category, discord.CategoryChannel):
            raise VoiceError("The category for new channels no longer exists.")
        return category

    async def _make(self, member, hub: Hub, source, config: dict) -> Room | None:
        guild = member.guild
        category = self._place(guild, hub, source)
        wanted = (*NEEDED, *(FOR_PANEL if config["panel"] else ()))
        if names := missing(category, guild.me, wanted):
            raise VoiceError(f"The bot is missing permissions: {', '.join(names)}.", 403)
        if category and len(category.channels) >= MOST_IN_CATEGORY:
            raise VoiceError(f"The category {category.name} is full. Discord allows {MOST_IN_CATEGORY} channels in it.")

        rules = keep(rules_of(source if hub.source == "hub" else category), usable_bits(guild.me))
        words = forbidden_words(config["words"])
        profile = await self.store.profile(member.id) if config["remember"] else Profile(member.id)
        taken = {room.number for room in self.rooms.values() if room.hub_id == hub.channel_id}
        number = next(n for n in range(1, len(taken) + 2) if n not in taken)
        name = profile.name if profile.name and allowed(profile.name, words) else compose(
            hub.name, member.display_name, number, words)
        friends = [guild.get_member(user_id) for user_id in profile.allowed]
        draft = Room(
            0, hub.channel_id, number, member.id, now(), rules,
            locked=hub.locked if profile.locked is None else profile.locked,
            hidden=hub.hidden if profile.hidden is None else profile.hidden,
            # Somebody may have lost access to this part of the server since.
            allowed=tuple(friend.id for friend in friends if friend and member_can_enter(friend, rules)),
            blocked=profile.blocked,
        )
        options = {"user_limit": hub.user_limit if profile.user_limit is None else profile.user_limit}
        if bitrate := hub.bitrate if profile.bitrate is None else profile.bitrate:
            options["bitrate"] = min(bitrate * 1000, int(guild.bitrate_limit))
        if category == source.category:
            options["position"] = source.position   # Right below the creator channel.
        channel = await self._ask(guild.create_voice_channel(
            name, category=category, overwrites=overwrites(guild, draft, config["staff_role_id"]),
            reason=f"Temporary channel for {member.display_name}"[:500], **options,
        ), category)

        async with self._lock(channel.id):
            room = replace(draft, channel_id=channel.id)
            try:
                await self.store.save(room)
                self.rooms[room.channel_id] = room
                if not member.voice or member.voice.channel != source:
                    raise discord.ClientException("The member left again.")
                await asyncio.wait_for(member.move_to(channel, reason="Their new temporary channel"), PATIENCE)
            except (discord.DiscordException, TimeoutError) as error:
                await self._remove(room, channel)
                if isinstance(error, discord.Forbidden):
                    raise VoiceError("The bot is not allowed to move you. It needs Move Members.", 403) from None
                return None
            self._last_created = {
                user_id: at for user_id, at in self._last_created.items() if at > time.monotonic() - 3600
            } | {member.id: time.monotonic()}
            await self.store.count_created()
            if config["panel"]:
                await self._post_panel(room, channel, member.mention)
            # Discord's event about the move may come later than its answer, so look again then.
            self._arm(room.channel_id, ARRIVAL_SECONDS)
        return self.rooms.get(room.channel_id)

    # ----------------------------------------------------- watching a channel

    @operation
    async def moved(self, member, before, after):
        """Somebody joined, left or switched voice channels."""
        if member.bot or before.channel == after.channel or self.guild is None or member.guild.id != self.guild.id:
            return
        if before.channel and before.channel.id in self.rooms:
            await self._check(before.channel.id)
        if after.channel and after.channel.id in self.rooms:
            await self._check(after.channel.id)
        elif after.channel and after.channel.id in self.hubs:
            await self._create(member, self.hubs[after.channel.id])

    def _arm(self, room_id: int, delay: float):
        """Look at a channel again later. There is one timer for each."""
        if timer := self._timers.pop(room_id, None):
            timer.cancel()
        if not self.stopping:
            self._timers[room_id] = self._spawn(self._later(room_id, delay))

    async def _later(self, room_id: int, delay: float):
        await asyncio.sleep(delay)
        # From here on, a new timer must not cancel this one.
        self._timers.pop(room_id, None)
        try:
            await self.check(room_id)
        except VoiceError:
            pass    # The plugin is stopping.
        except Exception:
            self.log.exception("Could not check a temporary channel.")

    @operation
    async def check(self, room_id: int):
        await self._check(room_id)

    async def _check(self, room_id: int):
        """Bring a channel in line with who is in it: delete it, or find a new owner."""
        async with self._lock(room_id):
            room, guild = self.rooms.get(room_id), self.guild
            if room is None or guild is None or guild.unavailable:
                return
            channel = guild.get_channel(room_id)
            if channel is None:
                await self._forget(room)
                return
            config = await self.config()
            people = occupants(channel)
            present = {member.id: member for member in people}
            order = [user_id for user_id in self._order.get(room_id, []) if user_id in present]
            self._order[room_id] = order + [user_id for user_id in present if user_id not in order]
            if timer := self._timers.pop(room_id, None):
                timer.cancel()

            if not people:
                room = await self._save(room, empty_since=room.empty_since or now())
                rest = room.empty_since + config["empty_seconds"] - now()
                if rest > 0:
                    self._arm(room_id, rest)
                    return
                if await self._remove(room, channel):
                    lasted = duration(now() - room.created_at)
                    await self._report(f"🗑️ **{plain(channel.name)}** was empty and is deleted after {lasted}.")
                return

            left_at = 0 if room.owner_id in present else room.owner_left_at or now()
            room = await self._save(room, empty_since=0, owner_left_at=left_at)
            if left_at and config["owner_gone"] == "pass":
                rest = left_at + config["owner_gone_minutes"] * 60 - now()
                if rest > 0:
                    self._arm(room_id, rest)
                    return
                free = [user_id for user_id in self._order[room_id] if not self.owned_by(user_id)]
                if free:
                    try:
                        await self._hand_over(room, channel, present[free[0]], config)
                    except VoiceError as error:
                        self._note_failure(f"A channel could not be passed on. {error.message}")
                        self._arm(room_id, RETRY_SECONDS)

    async def _remove(self, room: Room, channel) -> bool:
        """Delete a channel. If Discord refuses, try again later."""
        try:
            await self._ask(channel.delete(reason="Temporary channel"), channel)
        except VoiceError as error:
            if error.status != 404:
                self._note_failure(f"A temporary channel could not be deleted. {error.message}")
                self._arm(room.channel_id, RETRY_SECONDS)
                return False
        await self._forget(room)
        return True

    async def _forget(self, room: Room):
        await self.store.delete_room(room.channel_id)
        if timer := self._timers.pop(room.channel_id, None):
            timer.cancel()
        for memory in (self.rooms, self._order, self._renames, self._shown, self._locks):
            memory.pop(room.channel_id, None)

    @operation
    async def channel_deleted(self, channel):
        if channel.id in self.rooms:
            async with self._lock(channel.id):
                if room := self.rooms.get(channel.id):
                    await self._forget(room)

    @operation
    async def channel_changed(self, channel):
        """Staff can change a channel in Discord. Keep the control panel right."""
        if room := self.rooms.get(channel.id):
            await self._refresh(room, channel)

    @operation
    async def member_joined(self, member):
        """Discord drops rules for members who leave, so block them again when they come back."""
        for room_id in [room.channel_id for room in self.rooms.values() if member.id in room.blocked]:
            with contextlib.suppress(VoiceError):
                async with self.control(room_id, None) as (room, channel):
                    await self._apply(room, channel, room)

    @operation
    async def member_left(self, member):
        await self.store.delete_profile(member.id)

    # ------------------------------------------------------------ the panel

    def _signature(self, room: Room, channel) -> tuple:
        return (
            room.owner_id, room.locked, room.hidden, room.allowed, room.blocked, channel.user_limit, channel.bitrate,
        )

    async def _post_panel(self, room: Room, channel, mention: str) -> bool:
        view = self.make_panel_view(room)
        # Finished views are not remembered for the message, so the one given to Doppler answers.
        view.stop()
        embed = self.make_panel_embed(room, channel)
        try:
            message = await asyncio.wait_for(channel.send(mention or None, embed=embed, view=view, allowed_mentions=(
                discord.AllowedMentions(everyone=False, roles=False, users=True))), PATIENCE)
        except (TimeoutError, discord.HTTPException):
            return False
        room = self.rooms.get(room.channel_id, room)
        await self._save(room, panel_id=message.id)
        self._shown[room.channel_id] = self._signature(room, channel)
        return True

    async def _refresh(self, room: Room, channel):
        shown = self._signature(room, channel)
        if not room.panel_id or self._shown.get(room.channel_id) == shown:
            return
        self._shown[room.channel_id] = shown
        view = self.make_panel_view(room)
        view.stop()
        message = channel.get_partial_message(room.panel_id)
        if not await self._quietly(message.edit(embed=self.make_panel_embed(room, channel), view=view)):
            self._shown.pop(room.channel_id, None)

    # ------------------------------------------- the buttons in a channel of their own

    async def controls(self) -> tuple[int, int]:
        """The channel and ID of the message with the buttons for everybody's channel, or zeros."""
        channel_id, _, message_id = (await self.settings.get("controls")).partition(":")
        return (int(channel_id), int(message_id)) if channel_id.isdecimal() and message_id.isdecimal() else (0, 0)

    @operation
    async def post_controls(self, channel_id: int):
        """Post that message, and remove the previous one."""
        guild, old = self._require_guild(), await self.controls()
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise VoiceError("Choose a normal text channel for the buttons.")
        if names := missing(channel, guild.me, FOR_PANEL):
            raise VoiceError(f"The bot needs {', '.join(names)} in #{channel.name}.", 403)
        embed, view = self.make_controls()
        # Finished views are not remembered for the message, so the one given to Doppler answers.
        view.stop()
        message = await self._ask(channel.send(embed=embed, view=view), channel)
        await self.settings.set("controls", f"{channel.id}:{message.id}")
        await self._delete_controls(guild, *old)

    @operation
    async def remove_controls(self):
        guild, old = self._require_guild(), await self.controls()
        await self.settings.set("controls", "")
        await self._delete_controls(guild, *old)

    async def _delete_controls(self, guild, channel_id: int, message_id: int):
        channel = guild.get_channel(channel_id)
        if isinstance(channel, discord.TextChannel) and message_id:
            await self._quietly(channel.get_partial_message(message_id).delete())

    # --------------------------------------------------------------- control

    async def is_staff(self, member) -> bool:
        if member.guild_permissions.administrator or member.guild_permissions.manage_channels:
            return True
        role_id = (await self.config())["staff_role_id"]
        return bool(role_id) and any(role.id == role_id for role in member.roles)

    def find(self, member, channel_id: int) -> int:
        """The channel a command is about: where it was written, where the member is, or the one they own."""
        if channel_id in self.rooms:
            return channel_id
        if member.voice and member.voice.channel and member.voice.channel.id in self.rooms:
            return member.voice.channel.id
        if room := self.owned_by(member.id):
            return room.channel_id
        raise VoiceError("Join a temporary voice channel first, or write this in its chat.")

    @contextlib.asynccontextmanager
    async def control(self, room_id: int, actor, *, anybody: bool = False):
        """One change at a time for each channel, by its owner, staff or the dashboard (None)."""
        guild = self._require_guild()
        if room_id not in self.rooms:
            raise VoiceError("This is not a temporary channel, or it is deleted already.", 404)
        async with self._lock(room_id):
            room, channel = self.rooms.get(room_id), guild.get_channel(room_id)
            if room is None or channel is None:
                raise VoiceError("This channel is deleted already.", 404)
            if actor is not None and not anybody and actor.id != room.owner_id and not await self.is_staff(actor):
                raise VoiceError("Only the channel's owner can do that.", 403)
            yield room, channel

    async def _apply(self, old: Room, channel, new: Room):
        """Send the rules to Discord, and only keep the change if that worked."""
        rules = overwrites(channel.guild, new, (await self.config())["staff_role_id"])
        await self._ask(channel.edit(overwrites=rules, reason="Temporary channel"), channel)
        if new != old:
            await self.store.save(new)
            self.rooms[new.channel_id] = new
        await self._refresh(new, channel)

    async def _remember(self, room: Room, actor, **changes):
        """Keep what owners choose for their next channel. What staff change is not their choice."""
        if actor is None or actor.id != room.owner_id or not (await self.config())["remember"]:
            return
        profile = await self.store.profile(actor.id)
        for key, value in changes.items():
            profile = replace(profile, **{key: value(getattr(profile, key)) if callable(value) else value})
        await self.store.save(profile)

    async def _check_text(self, text: str, longest: int, what: str) -> str:
        text = tidy(text)
        if len(text) > longest:
            raise VoiceError(f"The {what} can have at most {longest} characters.")
        if not allowed(text, forbidden_words((await self.config())["words"])):
            raise VoiceError(f"That {what} is not allowed here. Links and some words cannot be used.")
        return text

    @operation
    async def rename(self, room_id: int, actor, name: str) -> str:
        name = await self._check_text(name, MAX_NAME, "name")
        if not name:
            raise VoiceError("Write a name first.")
        async with self.control(room_id, actor) as (room, channel):
            if name != channel.name:
                times = self._renames.setdefault(room_id, deque(maxlen=RENAMES))
                if len(times) == RENAMES and (wait := times[0] + RENAME_SECONDS - time.monotonic()) > 0:
                    raise VoiceError(
                        f"Discord allows {RENAMES} new names in {RENAME_SECONDS // 60} minutes. "
                        f"Try again in {duration(math.ceil(wait))}.", 429)
                times.append(time.monotonic())
                await self._ask(channel.edit(name=name, reason="Temporary channel"), channel)
            await self._remember(room, actor, name=name)
        return name

    @operation
    async def set_limit(self, room_id: int, actor, limit: int) -> int:
        if type(limit) is not int or not 0 <= limit <= MAX_LIMIT:
            raise VoiceError(f"The limit must be a whole number from 0 to {MAX_LIMIT}. 0 means no limit.")
        async with self.control(room_id, actor) as (room, channel):
            edited = await self._ask(channel.edit(user_limit=limit, reason="Temporary channel"), channel)
            await self._remember(room, actor, user_limit=limit)
            await self._refresh(room, edited or channel)
        return limit

    @operation
    async def set_bitrate(self, room_id: int, actor, kbps: int) -> int:
        """How good it sounds. Boosts decide how much the server may use."""
        most = min(int(self._require_guild().bitrate_limit) // 1000, MAX_BITRATE)
        if type(kbps) is not int or not MIN_BITRATE <= kbps <= most:
            raise VoiceError(f"The quality can be from {MIN_BITRATE} to {most} kbps on this server.")
        async with self.control(room_id, actor) as (room, channel):
            edited = await self._ask(channel.edit(bitrate=kbps * 1000, reason="Temporary channel"), channel)
            await self._remember(room, actor, bitrate=kbps)
            await self._refresh(room, edited or channel)
        return kbps

    @operation
    async def set_status(self, room_id: int, actor, text: str) -> str:
        text = await self._check_text(text, MAX_STATUS, "status")
        async with self.control(room_id, actor) as (_, channel):
            if not channel.permissions_for(channel.guild.me).set_voice_channel_status:
                raise VoiceError("The bot needs the permission Set Voice Channel Status for that.", 403)
            await self._ask(channel.edit(status=text or None, reason="Temporary channel"), channel)
        return text

    @operation
    async def close(self, room_id: int, actor, *, locked: bool | None = None, hidden: bool | None = None) -> Room:
        """Lock, unlock, hide or show. None switches nothing."""
        async with self.control(room_id, actor) as (room, channel):
            return await self._close(room, channel, actor, locked, hidden)

    @operation
    async def toggle(self, room_id: int, actor, key: str) -> Room:
        async with self.control(room_id, actor) as (room, channel):
            value = not getattr(room, key)
            return await self._close(
                room, channel, actor, value if key == "locked" else None, value if key == "hidden" else None)

    async def _close(self, room: Room, channel, actor, locked: bool | None, hidden: bool | None) -> Room:
        changes = {key: value for key, value in (("locked", locked), ("hidden", hidden)) if value is not None}
        new = replace(room, **changes)
        if new.locked or new.hidden:
            inside = [member.id for member in occupants(channel)]
            others = [user_id for user_id in inside if user_id != room.owner_id and user_id not in room.allowed]
            new = replace(new, guests=tuple(dict.fromkeys((*room.guests, *others)))[-MAX_LIMIT:])
        else:
            new = replace(new, guests=())
        if new != room:
            await self._apply(room, channel, new)
        await self._remember(room, actor, **changes)
        return new

    # ---------------------------------------------------------------- people

    @operation
    async def allow(self, room_id: int, actor, target):
        async with self.control(room_id, actor) as (room, channel):
            if target.id == room.owner_id:
                raise VoiceError("The owner can always join.")
            if not member_can_enter(target, room.rules):
                raise VoiceError(f"{plain(target.display_name)} has no access to this part of the server, "
                                 "so you cannot let them in.", 403)
            if target.id not in room.allowed:
                if len(room.allowed) >= MAX_PEOPLE:
                    raise VoiceError(f"You can allow at most {MAX_PEOPLE} people. Reset somebody first.")
                await self._apply(room, channel, replace(
                    room, allowed=_with(room.allowed, target.id), blocked=_without(room.blocked, target.id),
                    guests=_without(room.guests, target.id),
                ))
            await self._remember(
                room, actor, allowed=lambda people: _with(people, target.id)[-MAX_PEOPLE:],
                blocked=lambda people: _without(people, target.id),
            )

    async def _check_target(self, room: Room, target):
        if target.id == room.owner_id:
            raise VoiceError("That is the channel's owner.")
        if target.id == target.guild.me.id:
            raise VoiceError("The bot has to stay, or the channel would stop working.")
        if await self.is_staff(target) or target.guild_permissions.move_members:
            raise VoiceError("Staff cannot be kept out.", 403)

    @operation
    async def block(self, room_id: int, actor, target):
        async with self.control(room_id, actor) as (room, channel):
            await self._check_target(room, target)
            if target.id not in room.blocked:
                if len(room.blocked) >= MAX_PEOPLE:
                    raise VoiceError(f"You can block at most {MAX_PEOPLE} people. Reset somebody first.")
                await self._apply(room, channel, replace(
                    room, blocked=_with(room.blocked, target.id), allowed=_without(room.allowed, target.id),
                    guests=_without(room.guests, target.id),
                ))
            await self._remember(
                room, actor, blocked=lambda people: _with(people, target.id)[-MAX_PEOPLE:],
                allowed=lambda people: _without(people, target.id),
            )
            if target in channel.members:
                await self._ask(target.move_to(None, reason="Blocked from a temporary channel"), channel)

    @operation
    async def reset(self, room_id: int, actor, target):
        """Neither allowed nor blocked any more."""
        async with self.control(room_id, actor) as (room, channel):
            new = replace(room, **{key: _without(getattr(room, key), target.id) for key in (
                "allowed", "blocked", "guests")})
            if new == room:
                raise VoiceError(f"{plain(target.display_name)} is neither allowed nor blocked here.")
            await self._apply(room, channel, new)
            await self._remember(room, actor, **dict.fromkeys(
                ("allowed", "blocked"), lambda people: _without(people, target.id)))

    @operation
    async def kick(self, room_id: int, actor, target):
        async with self.control(room_id, actor) as (room, channel):
            if target not in channel.members:
                raise VoiceError(f"{plain(target.display_name)} is not in the channel.")
            await self._check_target(room, target)
            # Otherwise somebody removed from a locked channel could walk right back in.
            new = replace(room, allowed=_without(room.allowed, target.id), guests=_without(room.guests, target.id))
            if new != room:
                await self._apply(room, channel, new)
            await self._ask(target.move_to(None, reason="Removed from a temporary channel"), channel)

    async def _hand_over(self, room: Room, channel, target, config: dict):
        guests = _without(room.guests, target.id)
        if (room.locked or room.hidden) and any(member.id == room.owner_id for member in channel.members):
            guests = _with(guests, room.owner_id)
        await self._apply(room, channel, replace(
            room, owner_id=target.id, owner_left_at=0, guests=guests, allowed=_without(room.allowed, target.id),
            blocked=_without(room.blocked, target.id),
        ))
        await self._tell(channel, f"👑 {target.mention} is the owner of this channel now.")

    def _check_new_owner(self, channel, target):
        if target.bot:
            raise VoiceError("A bot cannot own a channel.")
        if target not in channel.members:
            raise VoiceError("The new owner has to be in the channel.")
        if self.owned_by(target.id):
            raise VoiceError(f"{plain(target.display_name)} already owns a temporary channel.")

    @operation
    async def transfer(self, room_id: int, actor, target):
        async with self.control(room_id, actor) as (room, channel):
            self._check_new_owner(channel, target)
            await self._hand_over(room, channel, target, await self.config())

    @operation
    async def claim(self, room_id: int, actor):
        """Take over a channel whose owner is gone."""
        async with self.control(room_id, actor, anybody=True) as (room, channel):
            if room.owner_id == actor.id:
                raise VoiceError("This channel is yours already.")
            self._check_new_owner(channel, actor)
            config, staff = await self.config(), await self.is_staff(actor)
            if any(member.id == room.owner_id for member in channel.members):
                raise VoiceError("The owner is still here. They can transfer the channel to you.")
            if not staff:
                if config["owner_gone"] == "keep":
                    raise VoiceError("Channels stay with their owner on this server.")
                wait = (room.owner_left_at or now()) + config["owner_gone_minutes"] * 60 - now()
                if wait > 0:
                    raise VoiceError(f"The owner may still come back. Try again in {duration(wait)}.")
            await self._hand_over(room, channel, actor, config)

    @operation
    async def delete(self, room_id: int, actor):
        async with self.control(room_id, actor) as (room, channel):
            name = channel.name
            if not await self._remove(room, channel):
                raise VoiceError(self.failure or "The channel could not be deleted.", 502)
        who = plain(actor.display_name) if actor else "the dashboard"
        await self._report(f"🗑️ **{plain(name)}** was deleted by {who}.")

    @operation
    async def post_panel(self, room_id: int, actor):
        async with self.control(room_id, actor) as (room, channel):
            old = room.panel_id
            if not await self._post_panel(room, channel, ""):
                raise VoiceError("The bot cannot write in this channel. It needs Send Messages and Embed Links.", 403)
            if old:
                await self._quietly(channel.get_partial_message(old).delete())

    async def describe(self, room_id: int) -> dict:
        room, guild = self.rooms.get(room_id), self._require_guild()
        channel = guild.get_channel(room_id)
        if room is None or channel is None:
            raise VoiceError("This channel is deleted already.", 404)
        hub = guild.get_channel(room.hub_id)
        return {
            "id": str(room_id), "name": channel.name, "owner": self.name_of(room.owner_id),
            "owner_here": any(member.id == room.owner_id for member in channel.members),
            "hub": hub.name if hub else None, "people": [member.display_name for member in occupants(channel)],
            "limit": channel.user_limit, "locked": room.locked, "hidden": room.hidden, "created_at": room.created_at,
            "allowed": [self.name_of(user_id) for user_id in room.allowed],
            "blocked": [self.name_of(user_id) for user_id in room.blocked],
        }

    @operation
    async def forget_member(self, member) -> bool:
        return await self.store.delete_profile(member.id)

    @operation
    async def forget_everybody(self):
        await self.store.delete_profiles()

    # ------------------------------------------------------ creator channels

    def hub_problems(self, guild, hub: Hub, config: dict) -> list[str]:
        """What keeps a creator channel from working, or should be looked at."""
        source = self._hub_channel(guild, hub.channel_id)
        if source is None:
            return ["This channel no longer exists. Remove it here and add another one."]
        found = []
        if names := missing(source, guild.me, (NEEDED[0], NEEDED[-1])):
            found.append(f"The bot is missing permissions in #{source.name}: {', '.join(names)}.")
        try:
            category = self._place(guild, hub, source)
        except VoiceError as error:
            return [*found, f"{error.message} Choose another one."]
        if names := missing(category, guild.me, (*NEEDED, *(FOR_PANEL if config["panel"] else ()))):
            where = f"in the category {category.name}" if category else "in its role"
            found.append(f"The bot is missing permissions {where}: {', '.join(names)}.")
        if category and len(category.channels) >= MOST_IN_CATEGORY:
            found.append(f"The category {category.name} is full, so no channel can be created.")
        if hub.role_id and guild.get_role(hub.role_id) is None:
            found.append("The role that members need no longer exists, so nobody can create a channel.")
        rules = rules_of(source if hub.source == "hub" else category)
        if names := lost(rules, usable_bits(guild.me)):
            found.append("New channels will not copy these permissions, because the bot does not have them itself: "
                         f"{', '.join(names)}.")
        if any(rule.is_role and rule.id == guild.id and rule.deny & SPEAK for rule in rules):
            found.append("Members cannot speak in new channels, because that is copied from "
                         f"{'this channel' if hub.source == 'hub' else 'the category'}.")
        if VERIFIER_ID in self.bot.plugins.manifests and not hub.role_id and can_enter(
                guild, guild.default_role.permissions, rules_of(source)):
            found.append("Members who are not verified yet can use this, too. Take Connect away from @everyone in "
                         "this channel, or choose the verified role as the role they need.")
        return found

    def notes(self) -> list[str]:
        if OFFICIAL_ID in self.bot.plugins.loaded:
            return ["Doppler's own Temporary Voice Channels plugin is running, too. Turn it off, or make sure that it "
                    "uses another channel. Otherwise members get two channels at once."]
        return []

    async def overview(self) -> dict:
        guild, config = self.guild, await self.config()
        base = {
            "connected": guild is not None, "created": await self.store.created(),
            "profiles": await self.store.count_profiles(), "failure": self.failure, "notes": self.notes(),
            "panel": config["panel"],
            "limits": {
                "hubs": MAX_HUBS, "template": MAX_TEMPLATE, "name": MAX_NAME, "user_limit": MAX_LIMIT,
                "most": MOST_ROOMS, "min_bitrate": MIN_BITRATE,
                "max_bitrate": min(int(guild.bitrate_limit) // 1000, MAX_BITRATE) if guild else MAX_BITRATE,
            },
        }
        if guild is None:
            return {**base, "hubs": [], "rooms": [], "options": {"channels": [], "categories": [], "roles": []}}
        hubs = []
        for hub in self.hubs.values():
            channel = self._hub_channel(guild, hub.channel_id)
            hubs.append({
                "id": str(hub.channel_id), "channel": channel.name if channel else None,
                "category_id": str(hub.category_id), "name": hub.name, "user_limit": hub.user_limit,
                "bitrate": hub.bitrate, "locked": hub.locked, "hidden": hub.hidden, "role_id": str(hub.role_id),
                "most": hub.most, "source": hub.source, "problems": self.hub_problems(guild, hub, config),
                "rooms": sum(room.hub_id == hub.channel_id for room in self.rooms.values()),
            })
        rooms = sorted(self.rooms.values(), key=lambda room: -room.created_at)
        return {
            **base, "hubs": hubs,
            "rooms": [await self.describe(room.channel_id) for room in rooms if guild.get_channel(room.channel_id)],
            "options": {
                "channels": [
                    {"id": str(channel.id), "name": channel.name, "group": category.name if category else ""}
                    for category, channels in guild.by_category() for channel in channels
                    if self._usable_as_hub(guild, channel)
                ],
                "categories": [{"id": str(c.id), "name": c.name} for c in guild.categories],
                "roles": [
                    {"id": str(role.id), "name": role.name} for role in sorted(guild.roles, reverse=True)
                    if not role.is_default()
                ],
            },
        }

    def _usable_as_hub(self, guild, channel) -> bool:
        return isinstance(channel, discord.VoiceChannel) and channel.id not in self.hubs \
            and channel.id not in self.rooms and channel != guild.afk_channel

    def _check_hub(self, guild, hub: Hub):
        def number(value, low, high, label):
            if type(value) is not int or not low <= value <= high:
                raise VoiceError(f"{label} must be a whole number from {low} to {high}.")

        if not isinstance(hub.name, str) or not tidy(hub.name):
            raise VoiceError("Write a name for new channels.")
        if len(hub.name) > MAX_TEMPLATE:
            raise VoiceError(f"The name can have at most {MAX_TEMPLATE} characters.")
        number(hub.user_limit, 0, MAX_LIMIT, "The user limit")
        number(hub.most, 0, MOST_ROOMS, "The number of channels")
        if hub.bitrate != 0:
            number(hub.bitrate, MIN_BITRATE, MAX_BITRATE, "The bitrate")
        if type(hub.locked) is not bool or type(hub.hidden) is not bool:
            raise VoiceError("Locked and hidden must be on or off.")
        if hub.source not in SOURCES:
            raise VoiceError("Choose where permissions are copied from.")
        if hub.category_id and not isinstance(guild.get_channel(hub.category_id), discord.CategoryChannel):
            raise VoiceError("That category does not exist.")
        role = guild.get_role(hub.role_id) if hub.role_id else None
        if hub.role_id and (role is None or role.is_default()):
            raise VoiceError("That role does not exist.")

    @operation
    async def save_hub(self, channel_id: int, **values) -> Hub:
        """Add a creator channel, or change one. Anything that is not given stays as it is."""
        guild = self._require_guild()
        old = self.hubs.get(channel_id)
        if old is None:
            if not self._usable_as_hub(guild, guild.get_channel(channel_id)):
                raise VoiceError("Choose a normal voice channel that is not used for this or as the AFK channel.")
            if len(self.hubs) >= MAX_HUBS:
                raise VoiceError(f"There can be at most {MAX_HUBS} creator channels.")
        hub = replace(old or Hub(channel_id), **values)
        self._check_hub(guild, hub)
        hub = replace(hub, name=tidy(hub.name))
        await self._keep_hub(hub)
        if old is None:
            # Somebody may be in there already.
            for member in occupants(guild.get_channel(channel_id)):
                await self._create(member, hub)
        return hub

    async def _keep_hub(self, hub: Hub):
        if old := self.hubs.get(hub.channel_id):
            self.hubs[old.channel_id] = hub
            await self.store.save(hub)
            return
        await self.store.save(hub)
        self.hubs[hub.channel_id] = hub

    @operation
    async def create_hub(self, title: str, place_id: int | None = None, **values) -> tuple[Hub, str]:
        """Create the creator channel itself, in the category `place_id` (None for a new one, 0 for none)."""
        guild = self._require_guild()
        title = tidy(title) if isinstance(title, str) else ""
        if not title or len(title) > MAX_NAME:
            raise VoiceError(f"The channel needs a name with at most {MAX_NAME} characters.")
        if len(self.hubs) >= MAX_HUBS:
            raise VoiceError(f"There can be at most {MAX_HUBS} creator channels.")
        category = guild.get_channel(place_id) if place_id else None
        if place_id and not isinstance(category, discord.CategoryChannel):
            raise VoiceError("That category does not exist.")
        self._check_hub(guild, replace(Hub(0), **values))
        if names := missing(category, guild.me, NEEDED):
            raise VoiceError(f"The bot is missing permissions: {', '.join(names)}.", 403)
        if place_id is None:
            category = await self._ask(guild.create_category(
                "Voice channels", reason="Set up from Temp Voice Channels"))
        channel = await self._ask(guild.create_voice_channel(
            title, category=category, overwrites=self._copied(category), reason="Set up from Temp Voice Channels",
        ), category)
        hub = replace(Hub(channel.id), **values)
        hub = replace(hub, name=tidy(hub.name))
        await self._keep_hub(hub)
        return hub, channel.name

    def _copied(self, category) -> dict:
        """A category's rules, as far as the bot may set them, and its own access."""
        guild = self.guild
        bits = usable_bits(guild.me)
        result = {}
        for rule in keep(rules_of(category), bits):
            target = guild.get_role(rule.id) if rule.is_role else guild.get_member(rule.id)
            if target is not None and (rule.allow or rule.deny):
                result[target] = discord.PermissionOverwrite.from_pair(
                    discord.Permissions(rule.allow), discord.Permissions(rule.deny))
        result[guild.me] = discord.PermissionOverwrite(
            view_channel=True, connect=True, manage_channels=True, move_members=True)
        return result

    @operation
    async def remove_hub(self, channel_id: int, delete_channel: bool = False):
        """Stop using a creator channel. Channels made from it stay until they are empty."""
        guild = self._require_guild()
        if channel_id not in self.hubs:
            raise VoiceError("That creator channel does not exist any more.", 404)
        channel = self._hub_channel(guild, channel_id)
        if delete_channel and channel is not None:
            await self._ask(channel.delete(reason="Removed from Temp Voice Channels"), channel)
        await self.store.delete_hub(channel_id)
        self.hubs.pop(channel_id, None)


class _Refusal(Exception):
    """A member may not create a channel right now. Nothing is broken."""
