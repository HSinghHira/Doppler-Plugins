"""Runs the events. Buttons, commands, the page and the clock all end up here."""

import asyncio
import contextlib
import time
from dataclasses import dataclass
from datetime import UTC, tzinfo

import discord

from .errors import EventError
from .messages import NO_MENTIONS, buttons, card, closes_at, ends_at, full, notice, notify, people, phase
from .spec import LIMITS, MENTIONS, check, check_start
from .store import GOING, OPEN, WAITING, Store
from .when import DAY, REPEATS, following, zone

VERIFIER_ID = "verifier"
TICK = 20                # The longest wait before looking at the clock again.
RETRY = 5 * 60
REDRAW = 10              # Seconds between two updates of the same message, however many members sign up.
CLEAN = 3600
LATE = 15 * 60           # How long after the start a message about it still helps.
LETTERS = 5              # Private messages per look at the clock, so that other things are not held up.
MENTIONED = 50           # Members mentioned in one message.
MAX_OPEN = 50
PAGE = 50
CONNECTING = "The bot is still connecting to Discord. Try again in a moment."
UNKNOWN = "Something went wrong. The details are in the bot's log."
NOT_OPEN = {"closed": "Sign-ups for this event are closed.", "started": "This event has already started.",
            "cancelled": "This event was cancelled.", "ended": "This event is over."}
TROUBLE = (discord.HTTPException, OSError, TimeoutError)


@dataclass(frozen=True)
class Config:
    private: bool
    where: tzinfo
    who: str
    need_role_id: int
    keep: int


class EventService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.stopping = False
        self._post_at: dict[int, float] = {}       # When to try again after Discord refused.
        self._tell_at: dict[int, float] = {}
        self._redraw_at: dict[int, float] = {}
        self._clean_at = 0.0
        self._posted: set[int] = set()             # Messages that matter when they are deleted.
        self._lock = asyncio.Lock()                # Held while an event is posted, changed or closed.
        self._seats = asyncio.Lock()               # Held while places are given out. Never waits for Discord.
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._changed = asyncio.Event()            # Wakes the clock when something may be due sooner.
        self._task: asyncio.Task | None = None

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()
        await self.store.drop_unposted()
        self._posted = {int(found["message"].split()[1]) for found in await self.store.all() if found["message"]}

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="events-background")

    async def stop(self, patience: float = 8.0):
        """Refuse new work and let running work finish before Doppler closes the database."""
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while an event was still being handled.")
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise EventError("The plugin is restarting. Try again in a moment.", 503)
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

    def settings_changed(self):
        """Do not wait for the next attempt when the cause may just have been fixed."""
        self._post_at.clear()
        self._tell_at.clear()
        self.wake()

    async def _run(self):
        await self.bot.wait_until_ready()
        while not self.stopping:
            self._changed.clear()
            wait = TICK
            try:
                wait = await self.busy(self.tick())
            except Exception:
                if not self.stopping:
                    self.log.exception("Looking after the events failed.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), wait)

    # ------------------------------------------------------------------ setup

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while its members are not known yet."""
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        if guild is None or not guild.chunked or getattr(guild, "unavailable", False):
            return None
        return guild

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise EventError(CONNECTING, 503)
        return self.guild

    async def config(self) -> Config:
        values = await self.settings.all()
        return Config(
            private=values["notify_by"] == "private", where=zone(values["timezone"]) or UTC, who=values["who"],
            need_role_id=values["need_role_id"] if values["who"] == "role" else 0,
            keep=min(max(values["keep_days"], 1), 365) * DAY,
        )

    def hold_up(self, guild, config: Config) -> str | None:
        """Why nobody can sign up at the moment, or None."""
        if config.who == "role":
            role = guild.get_role(config.need_role_id) if config.need_role_id else None
            if role is None:
                return "Choose the role members need in the settings. Until then, nobody can sign up."
            if role.is_default():
                return "The role members need cannot be @everyone. Until you change it, nobody can sign up."
        # Installed rather than running: reloading Verifier must not let
        # everybody who is still unverified in.
        elif config.who != "always" and VERIFIER_ID in self.bot.plugins.manifests:
            return ("Verifier is installed, so nobody can sign up before you decide how to combine the two. In the "
                    "settings, set \"Who can sign up\" to members with a role and choose Verifier's verified role.")
        return None

    @staticmethod
    def missing(channel) -> list[str]:
        permissions = channel.permissions_for(channel.guild.me)
        needed = (("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("embed_links", "Embed Links"))
        return [name for key, name in needed if not getattr(permissions, key)]

    def _channel(self, channel_id: int) -> discord.TextChannel:
        channel = self._connected().get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise EventError("The channel is not a text channel or no longer exists.")
        if missing := self.missing(channel):
            raise EventError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        return channel

    async def get(self, event_id: int) -> dict:
        if (event := await self.store.get(event_id)) is None:
            raise EventError("That event does not exist any more.", 404)
        return event

    async def _open_event(self, event_id: int) -> dict:
        event = await self.get(event_id)
        if event["status"] != OPEN:
            raise EventError("This event is already over.")
        return event

    # ------------------------------------------------------------- signing up

    async def enter(self, member, event_id: int) -> str:
        """Give the member a place, or one on the waiting list. Returns what to tell them."""
        async with self._seats:
            event, now = await self.get(event_id), time.time()
            spec, state = event["spec"], phase(event, now)
            if event["status"] == "new":
                raise EventError("This event is just being posted. Try again in a moment.")
            signups = await self.store.signups(event_id)
            if member.id in signups[GOING]:
                return f"You are already signed up for **{spec['title']}**."
            if member.id in signups[WAITING]:
                return self._in_line(event, signups[WAITING].index(member.id) + 1)
            if state != OPEN:
                raise EventError(NOT_OPEN[state])
            if problem := self._unmet(member, spec, await self.config()):
                raise EventError(problem, 403)
            taken = full(spec, len(signups[GOING]))
            if taken and not spec["waitlist"]:
                raise EventError("All places are taken. If somebody leaves, you can sign up.")
            if not await self.store.enter(event_id, member.id, WAITING if taken else GOING, int(now)):
                raise EventError("This event has already started.")
            await self._count_changed(event)
        if taken:
            return self._in_line(event, len(signups[WAITING]) + 1)
        return (f"✅ You are signed up for **{spec['title']}**. It starts <t:{event['starts_at']}:F>, "
                f"<t:{event['starts_at']}:R>. If you cannot come, press **Leave**, so that somebody else can.")

    @staticmethod
    def _in_line(event: dict, position: int) -> str:
        return (f"🪑 All places for **{event['spec']['title']}** are taken. You are number {position} on the waiting "
                "list, and I will tell you when you get a place.")

    def _unmet(self, member, spec: dict, config: Config) -> str | None:
        if hold_up := self.hold_up(self._connected(), config):
            self.log.warning("%s could not sign up for an event. %s", member.id, hold_up)
            return "Nobody can sign up at the moment. Please tell the server's staff."
        own = {role.id for role in member.roles}
        if member.pending:
            return "Accept the server's rules in Discord first."
        if config.need_role_id and config.need_role_id not in own:
            return f"You need the role <@&{config.need_role_id}> to sign up."
        if spec["roles"] and not own & set(map(int, spec["roles"])):
            return f"You need the role {' or '.join(f'<@&{role}>' for role in spec['roles'])} to sign up."
        return None

    async def leave(self, user_id: int, event_id: int) -> str:
        """Give up a place. The next member on the waiting list gets it."""
        async with self._seats:
            event = await self._open_event(event_id)
            signups = await self.store.signups(event_id)
            if user_id not in signups[GOING] and user_id not in signups[WAITING]:
                raise EventError("You are not signed up for this event.")
            if event["starts_at"] <= time.time():
                raise EventError("This event has already started.")
            await self._free(event, [user_id])
        return f"You left **{event['spec']['title']}**."

    async def remove(self, user_id: int, event_id: int) -> str:
        """Staff takes somebody off the list, also after the start."""
        async with self._seats:
            event = await self._open_event(event_id)
            signups = await self.store.signups(event_id)
            if user_id not in signups[GOING] and user_id not in signups[WAITING]:
                raise EventError("That member is not signed up for this event.")
            await self._free(event, [user_id])
        return event["spec"]["title"]

    async def _free(self, event: dict, user_ids):
        """Take members off the list. Needs `_seats`."""
        await self.store.leave(event["id"], user_ids)
        await self._fill(event)
        await self._count_changed(event)

    async def _fill(self, event: dict):
        """Give free places to the waiting list. Needs `_seats`."""
        if event["status"] != OPEN or event["starts_at"] <= time.time():
            return
        signups, places = await self.store.signups(event["id"]), event["spec"]["places"]
        free = max(places - len(signups[GOING]), 0) if places else len(signups[WAITING])
        if moving := signups[WAITING][:free]:
            await self.store.move_up(event["id"], moving)
            self.wake()

    async def _count_changed(self, event: dict):
        await self.store.change(event["id"], stale=True)
        if not event["stale"]:
            self.wake()

    async def member_left(self, user_id: int):
        for event_id in await self.store.of_member(user_id):
            async with self._seats:
                event = await self.store.get(event_id)
                # Afterwards, the list shows who was there.
                if event and event["status"] == OPEN and event["starts_at"] > time.time():
                    await self._free(event, [user_id])

    async def _check_members(self):
        """Somebody may have left the server while the bot was offline."""
        for found in await self.store.open():
            async with self._seats:
                event, guild = await self.store.get(found["id"]), self.guild
                if guild is None or event is None or event["status"] != OPEN or event["starts_at"] <= time.time():
                    continue
                signups = await self.store.signups(event["id"])
                if gone := [user_id for user_id in (*signups[GOING], *signups[WAITING])
                            if guild.get_member(user_id) is None]:
                    await self._free(event, gone)

    # ------------------------------------------------------------------ clock

    async def tick(self, now: float | None = None) -> float:
        """Do everything that is due. Returns how many seconds to wait before the next look."""
        fixed = now
        if self.guild is None:
            return TICK
        now = fixed or time.time()
        if now >= self._clean_at:
            self._clean_at = now + CLEAN
            await self._check_members()
            async with self._lock:
                for event_id in await self.store.old(int(now - (await self.config()).keep)):
                    await self._delete(event_id)
        for found in await self.store.waiting():
            async with self._lock:
                if self.stopping:
                    return TICK
                # It may have been changed or deleted while another one was handled.
                if event := await self.store.get(found["id"]):
                    await self._look_after(event, fixed or time.time())
        more = await self._tell(fixed)
        return min(max(await self._next(fixed or time.time(), more), 0.5), TICK)

    async def _next(self, now: float, more: bool) -> float:
        """Seconds until something is due."""
        moments = [now + TICK, *([now] if more else [])]
        for event in await self.store.waiting():
            event_id = event["id"]
            if event["status"] == OPEN:
                starts_at = event["starts_at"]
                moments += [moment for moment in (
                    starts_at, closes_at(event), ends_at(event),
                    *(starts_at - minutes * 60 for minutes in event["spec"]["reminders"]),
                ) if moment > now]
            if event["post"]:
                moments.append(self._post_at.get(event_id, now))
            if event["stale"]:
                moments.append(self._redraw_at.get(event_id, now))
        return min(moments) - now

    async def _look_after(self, event: dict, now: float):
        event_id = event["id"]
        if event["status"] == OPEN:
            if now >= ends_at(event):
                await self._close(event, "ended", now, again=True)
            else:
                await self._remind(event, now)
                if event["post"] and self._post_at.get(event_id, 0) <= now:
                    await self._post_later(event, now)
            event = await self.get(event_id)
        if not event["stale"] and event["message"] and event["phase"] != phase(event, now):
            await self.store.change(event_id, stale=True)
            event["stale"] = True
            self._redraw_at.pop(event_id, None)
        if event["stale"] and self._redraw_at.get(event_id, 0) <= now:
            await self._redraw(event, now)

    async def _remind(self, event: dict, now: float):
        """Of several reminders that were missed while the bot was offline, only one is sent."""
        moments = [event["starts_at"] - minutes * 60 for minutes in event["spec"]["reminders"]]
        if due := [moment for moment in moments if event["checked_at"] < moment <= now]:
            helps = now < event["starts_at"] or max(due) == event["starts_at"] and now < event["starts_at"] + LATE
            async with self._seats:
                await self.store.remind(event["id"], int(now), tell=helps)

    async def _close(self, event: dict, status: str, now: float, *, again: bool, tell: bool = False):
        """`again` lets an event that repeats go on with the next one."""
        spec, next_at = event["spec"], None
        if again and spec["repeat"]:
            where = (await self.config()).where
            # The next one must still take sign-ups when it is posted.
            next_at = following(event["starts_at"], spec["repeat"], where, max(now + spec["closes"] * 60 + 60,
                                                                               event["starts_at"]))
        async with self._seats:
            await self.store.close(event["id"], status, now, next_at, tell=tell)
        for times in (self._post_at, self._tell_at, self._redraw_at):
            times.pop(event["id"], None)

    async def _post_later(self, event: dict, now: float):
        """Post an event that follows another one. Nobody is there to read an error, so the page shows it."""
        event_id = event["id"]
        # Before sending, so that trouble with the database cannot make the bot post again and again.
        await self.store.change(event_id, post=False)
        try:
            await self._publish(event, self._channel(int(event["spec"]["channel_id"])), silent=False)
        except Exception as error:
            self._post_at[event_id] = now + RETRY
            await self._failed(event, "The event is not posted yet.", error)
            await self.store.change(event_id, post=True)
            return
        self._post_at.pop(event_id, None)
        await self.store.change(event_id, problem="")

    async def _failed(self, event: dict, what: str, error: Exception):
        expected = isinstance(error, EventError)
        problem = f"{what} {error.message if expected else UNKNOWN}"
        if not expected:
            self.log.error("Event %s: %s", event["id"], what, exc_info=error)
        elif problem != event["problem"]:
            self.log.warning("Event %s: %s", event["id"], problem)
        await self.store.change(event["id"], problem=problem)

    async def _redraw(self, event: dict, now: float):
        event_id, channel, state = event["id"], None, phase(event, now)
        self._redraw_at[event_id] = now + REDRAW
        # Before asking Discord, so that a sign-up in the meantime is not overlooked.
        await self.store.change(event_id, stale=False, phase=state)
        if event["message"]:
            channel_id, message_id = map(int, event["message"].split())
            channel = self._connected().get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        signups = await self.store.signups(event_id)
        try:
            await channel.get_partial_message(message_id).edit(
                embed=card(event, state, signups), view=buttons(event, state, len(signups[GOING])))
        except discord.NotFound:
            await self._message_gone(event["message"])
        except TROUBLE as error:
            self.log.warning("The message of event %s could not be updated: %s", event_id, type(error).__name__)
            self._redraw_at[event_id] = now + RETRY
            await self.store.change(event_id, stale=True)

    async def _message_gone(self, message: str):
        self._posted.discard(int(message.split()[1]))
        await self.store.message_gone(message)

    async def messages_deleted(self, channel_id: int, message_ids):
        for message_id in self._posted.intersection(message_ids):
            await self._message_gone(f"{channel_id} {message_id}")

    # ---------------------------------------------------------------- notices

    async def _tell(self, fixed: float | None) -> bool:
        """Send reminders and news to members. Returns whether there is more to do right away."""
        groups, now, config = {}, fixed or time.time(), await self.config()
        for found in await self.store.notices():
            groups.setdefault((found["event_id"], found["kind"]), []).append(found)
        letters, more = LETTERS, False
        for (event_id, kind), notices in groups.items():
            event = await self.store.get(event_id)
            if event is None or now > event["starts_at"] + LATE or (
                    kind != "cancelled" and event["status"] != OPEN):
                await self.store.take(notices)
                continue
            if self._tell_at.get(event_id, 0) > now:
                continue
            private = [found for found in notices if config.private and not found["public"]]
            if private:
                await self._write(event, kind, private[:letters], now)
                letters -= len(private[:letters])
                more = True    # Also those that now have to be mentioned in the channel.
            else:
                more |= await self._mention(event, kind, notices, now)
        return more

    async def _write(self, event: dict, kind: str, notices: list[dict], now: float):
        """Private messages. Members who do not accept them are mentioned in the channel afterwards."""
        guild, link = self._connected(), ""
        if event["message"]:
            link = f"\nhttps://discord.com/channels/{guild.id}/{event['message'].replace(' ', '/')}"
        for found in notices:
            if self.stopping:
                return
            # Before sending, so that trouble with the database cannot make the bot write again and again.
            await self.store.take([found])
            if (member := guild.get_member(found["user_id"])) is None:
                continue
            try:
                await member.send(notice(event, kind, now) + link, allowed_mentions=NO_MENTIONS)
            except TROUBLE:
                await self.store.put_back([found], public=True)

    async def _mention(self, event: dict, kind: str, notices: list[dict], now: float) -> bool:
        """One message in the channel for up to `MENTIONED` members."""
        event_id, now_told = event["id"], notices[:MENTIONED]
        await self.store.take(now_told)
        ids = [found["user_id"] for found in now_told if self._connected().get_member(found["user_id"])]
        if not ids:
            return len(notices) > MENTIONED
        allowed = discord.AllowedMentions(everyone=False, roles=False, users=[discord.Object(user) for user in ids])
        try:
            await self._reply(event, content=f"{notice(event, kind, now)}\n{people(ids)}", allowed_mentions=allowed)
        except Exception as error:
            self._tell_at[event_id] = now + RETRY
            await self.store.put_back(now_told, public=True)
            await self._failed(event, "Members could not be told.", error)
            return False
        self._tell_at.pop(event_id, None)
        if event["problem"] and not event["post"]:
            await self.store.change(event_id, problem="")
        return len(notices) > MENTIONED

    async def _reply(self, event: dict, **message):
        """Post in the event's channel, as a reply to it where that is possible."""
        channel = self._channel(int(event["spec"]["channel_id"]))
        if event["message"] and channel.permissions_for(channel.guild.me).read_message_history:
            message["reference"] = discord.MessageReference(
                message_id=int(event["message"].split()[1]), channel_id=channel.id, guild_id=channel.guild.id,
                fail_if_not_exists=False,
            )
        return await self._send(channel, **message)

    @staticmethod
    async def _send(channel, *, picture: bool = False, **message):
        try:
            return await channel.send(**message)
        except discord.Forbidden:
            raise EventError(f"Discord does not let the bot post in #{channel.name}.", 403) from None
        except discord.HTTPException as error:
            hint = " Check the address of the picture." if error.status == 400 and picture else ""
            raise EventError(f"Discord did not take the message (error {error.status}).{hint}", 502) from None
        except (OSError, TimeoutError):
            raise EventError("Discord could not be reached.", 502) from None

    # --------------------------------------------------------------- changing

    def _check_choices(self, spec: dict, before: dict | None):
        """Roles and voice channels must exist, unless the event already had them."""
        guild, known = self._connected(), before or {"roles": [], "mention": "none", "voice_id": ""}
        new = set(spec["roles"]) - set(known["roles"])
        if spec["mention"] not in MENTIONS and spec["mention"] != known["mention"]:
            new.add(spec["mention"])
        for role_id in new:
            if int(role_id) == guild.id or guild.get_role(int(role_id)) is None:
                raise EventError("That role does not exist.")
        if spec["voice_id"] not in ("", known["voice_id"]) and not isinstance(
                guild.get_channel(int(spec["voice_id"])), discord.VoiceChannel | discord.StageChannel):
            raise EventError("That voice channel does not exist.")

    async def create(self, values, starts_at, host_id: int = 0) -> dict:
        spec, now = check(values), time.time()
        starts_at = check_start(starts_at, spec, now)
        async with self._lock:
            if hold_up := self.hold_up(self._connected(), await self.config()):
                raise EventError(hold_up)
            channel = self._channel(int(spec["channel_id"]))
            self._check_choices(spec, None)
            if len(await self.store.open()) >= MAX_OPEN:
                raise EventError(f"There can be at most {MAX_OPEN} events at the same time.")
            event_id = await self.store.add(spec, host_id, int(now), starts_at)
            try:
                await self._publish(await self.get(event_id), channel, silent=False)
            except Exception:
                await self.store.delete(event_id)
                raise
        self.wake()
        return {"id": str(event_id), "title": spec["title"], "starts_at": starts_at, "channel": channel.name}

    async def _publish(self, event: dict, channel, *, silent: bool):
        """Post the message with the buttons. `silent` notifies nobody."""
        spec, state, signups = event["spec"], phase(event, time.time()), await self.store.signups(event["id"])
        view = buttons(event, state, len(signups[GOING]))
        # Before asking Discord, so that a sign-up in the meantime is not overlooked.
        await self.store.change(event["id"], stale=False)
        posted = await self._send(channel, picture=bool(spec["image"]), embed=card(event, state, signups),
                                  **({"view": view} if view else {}), **notify("none" if silent else spec["mention"]))
        try:
            await self.store.change(event["id"], status=OPEN, message=f"{channel.id} {posted.id}", phase=state,
                                    post=False)
        except Exception:
            with contextlib.suppress(*TROUBLE):
                await posted.delete()
            raise
        self._posted.add(posted.id)

    async def save(self, event_id: int, values, starts_at) -> dict:
        """Change an event. Sign-ups stay, and members are told about a new time."""
        spec, now = check(values), time.time()
        async with self._lock:
            event = await self._open_event(event_id)
            before, moved = event["spec"], starts_at != event["starts_at"]
            if moved:
                if event["starts_at"] <= now:
                    raise EventError("This event has already started, so its start cannot be changed.")
                check_start(starts_at, spec, now)
            starts_at = starts_at if moved else event["starts_at"]
            if spec["channel_id"] != before["channel_id"]:
                if event["message"] and self._channel_of(event) is not None:
                    raise EventError("An event stays in its channel. Cancel it and create a new one instead.")
                self._channel(int(spec["channel_id"]))
            self._check_choices(spec, before)
            async with self._seats:
                changes = {"checked_at": int(now)} if moved or spec["reminders"] != before["reminders"] else {}
                await self.store.change(event_id, spec=spec, starts_at=starts_at, stale=True, **changes)
                if moved:
                    await self.store.moved(event_id)
                event = await self.get(event_id)
                await self._fill(event)
            self._redraw_at.pop(event_id, None)
            self._post_at.pop(event_id, None)
            await self._redraw(event, now)
        self.wake()
        return {"id": str(event_id), "title": spec["title"], "starts_at": starts_at}

    async def post_again(self, event_id: int) -> str:
        """After somebody deleted the message. Notifies nobody."""
        async with self._lock:
            event = await self._open_event(event_id)
            if event["message"] and self._channel_of(event) is not None:
                raise EventError("The event's message is still there.")
            channel = self._channel(int(event["spec"]["channel_id"]))
            # An event that was never posted is news to everybody.
            await self._publish(event, channel, silent=not event["post"])
            await self.store.change(event_id, problem="")
        self.wake()
        return channel.name

    async def cancel(self, event_id: int, *, skip: bool = False) -> dict:
        """Call it off and tell who signed up. `skip` lets an event that repeats go on with the next one."""
        async with self._lock:
            event, now = await self._open_event(event_id), time.time()
            self._connected()
            if skip and not event["spec"]["repeat"]:
                raise EventError("This event does not repeat, so there is no next one.")
            await self._close(event, "cancelled", now, again=skip, tell=event["starts_at"] > now)
            await self._redraw(await self.get(event_id), now)
        self.wake()
        return {"title": event["spec"]["title"]}

    async def delete(self, event_id: int) -> str:
        """Forget an event that is over. Its message stays."""
        async with self._lock:
            event = await self.get(event_id)
            if event["status"] == OPEN:
                raise EventError("Cancel the event before you delete it.")
            await self._delete(event_id)
        return event["spec"]["title"]

    async def _delete(self, event_id: int):
        if (event := await self.store.get(event_id)) and event["message"]:
            self._posted.discard(int(event["message"].split()[1]))
        await self.store.delete(event_id)
        for times in (self._post_at, self._tell_at, self._redraw_at):
            times.pop(event_id, None)

    # ---------------------------------------------------------------- reading

    def _channel_of(self, event: dict):
        return self.guild.get_channel(int(event["spec"]["channel_id"])) if self.guild else None

    def _person(self, user_id: int) -> dict:
        member = self.guild.get_member(user_id) if self.guild else None
        return {"id": str(user_id), "name": member.display_name if member else f"User {user_id}",
                "present": member is not None}

    @staticmethod
    def _usual(item) -> str:
        return str(item.id) if item is not None else ""

    async def options(self) -> dict:
        """What can be chosen for an event."""
        guild = self._connected()
        everyone = guild.me.guild_permissions.mention_everyone
        channels = [(category.name if category else "", channel)
                    for category, channels in guild.by_category() for channel in channels]
        return {
            # Only what exists: the form would otherwise show a deleted channel or role.
            "usual": {
                "channel_id": self._usual(guild.get_channel(await self.settings.get("default_channel_id"))),
                "mention": self._usual(guild.get_role(await self.settings.get("default_role_id"))) or "none",
            },
            "channels": [{"id": str(channel.id), "name": channel.name, "category": category,
                          "missing": self.missing(channel)}
                         for category, channel in channels if isinstance(channel, discord.TextChannel)],
            "voice": [{"id": str(channel.id), "name": channel.name, "category": category}
                      for category, channel in channels
                      if isinstance(channel, discord.VoiceChannel | discord.StageChannel)],
            "roles": [{"id": str(role.id), "name": role.name, "mentionable": role.mentionable or everyone}
                      for role in sorted(guild.roles, reverse=True) if not role.is_default()],
            "everyone": everyone,
        }

    def _trouble(self, event: dict) -> str | None:
        """What is or will be in the way of this event."""
        if event["status"] != OPEN or self.guild is None:
            return event["problem"] or None
        spec = event["spec"]
        try:
            self._channel(int(spec["channel_id"]))
        except EventError as error:
            return error.message
        if event["problem"]:
            return event["problem"]
        if not event["message"]:
            return None if event["post"] else (
                "The message was deleted in Discord, so nobody can sign up. Post it again, or cancel the event.")
        if spec["roles"] and all(self.guild.get_role(int(role)) is None for role in spec["roles"]):
            return "The roles that members need no longer exist, so nobody can sign up."
        if spec["voice_id"] and self.guild.get_channel(int(spec["voice_id"])) is None:
            return "The voice channel of this event no longer exists."
        return None

    async def overview(self) -> dict:
        guild, counts, now, config = self.guild, await self.store.counts(), time.time(), await self.config()
        events = []
        for event in await self.store.all():
            if event["status"] == "new":
                continue
            channel = self._channel_of(event)
            events.append({
                **{key: event[key] for key in ("spec", "status", "created_at", "starts_at", "closed_at")},
                "id": str(event["id"]), "phase": phase(event, now), "ends_at": ends_at(event),
                "going": counts.get((event["id"], GOING), 0), "waiting": counts.get((event["id"], WAITING), 0),
                "host": self._person(event["host_id"])["name"] if event["host_id"] else "Dashboard",
                "channel": channel.name if channel else None,
                "posted": bool(event["message"] and channel), "problem": self._trouble(event),
            })
        name = await self.settings.get("timezone")
        return {
            "connected": guild is not None, "events": events, "limits": {**LIMITS, "open": MAX_OPEN},
            "hold_up": self.hold_up(guild, config) if guild else None, "private": config.private,
            "repeats": [{"days": days, "name": name} for days, name in REPEATS.items()],
            "zone": str(config.where),
            "zone_problem": None if zone(name) else
            "The time zone in the settings does not exist, so UTC is used. Use a name such as Europe/Berlin.",
        }

    async def people(self, event_id: int, offset: int) -> dict:
        """Who signed up: first those with a place, then the waiting list."""
        await self.get(event_id)
        signups = await self.store.signups(event_id)
        everybody = [(user_id, state) for state in (GOING, WAITING) for user_id in signups[state]]
        return {"total": len(everybody), "offset": offset, "size": PAGE,
                "people": [{**self._person(user_id), "state": state}
                           for user_id, state in everybody[offset:offset + PAGE]]}

    async def upcoming(self, member) -> list[dict]:
        """The events a member can see, for `/events`."""
        guild, own, counts = self._connected(), await self.store.of_member(member.id), await self.store.counts()
        found = []
        for event in sorted(await self.store.open(), key=lambda event: event["starts_at"]):
            channel = self._channel_of(event)
            if event["message"] and channel is not None and channel.permissions_for(member).view_channel:
                found.append({**event, "own": own.get(event["id"]), "going": counts.get((event["id"], GOING), 0),
                              "link": f"https://discord.com/channels/{guild.id}/{event['message'].replace(' ', '/')}"})
        return found
