"""Runs the polls. Buttons, commands, the page and the clock all end up here."""

import asyncio
import contextlib
import time
from dataclasses import dataclass
from datetime import UTC, tzinfo

import discord

from . import messages
from .errors import PollError
from .neighbour import objects
from .spec import (
    FIXED,
    LIMITS,
    MENTIONS,
    add_id,
    answers,
    check,
    check_start,
    direct,
    member_answer,
    most,
    number_options,
)
from .store import CANCELLED, ENDED, OPEN, PLANNED, Store
from .tally import count
from .when import DAY, HOUR, REPEATS, following, zone

VERIFIER_ID = "verifier"
TICK = 20                # The longest wait before looking at the clock again.
RETRY = 5 * 60
REDRAW = 10              # Seconds between two updates of the same message, however many members vote.
CLEAN = 3600
MAX_OPEN = 50            # Running and planned ones.
PAGE = 50
CONNECTING = "The bot is still connecting to Discord. Try again in a moment."
UNKNOWN = "Something went wrong. The details are in the bot's log."
OVER = "This poll is over."
TROUBLE = (discord.HTTPException, OSError, TimeoutError)


@dataclass(frozen=True)
class Config:
    where: tzinfo
    who: str
    need_role_id: int
    keep: int


class PollService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.stopping = False
        self._post_at: dict[int, float] = {}       # When to try again after Discord refused.
        self._tell_at: dict[int, float] = {}
        self._redraw_at: dict[int, float] = {}
        self._clean_at = 0.0
        self._posted: set[int] = set()             # Messages that matter when they are deleted.
        self._lock = asyncio.Lock()                # Held while a poll is posted, changed or closed.
        self._votes = asyncio.Lock()               # Held while votes are written. Never waits for Discord.
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._changed = asyncio.Event()            # Wakes the clock when something may be due sooner.
        self._task: asyncio.Task | None = None

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()
        await self.store.tidy()
        self._posted = {int(found["message"].split()[1]) for found in await self.store.all() if found["message"]}

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="polls-background")

    async def stop(self, patience: float = 8.0):
        """Refuse new work and let running work finish before Doppler closes the database."""
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a poll was still being handled.")
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise PollError("The plugin is restarting. Try again in a moment.", 503)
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
                    self.log.exception("Looking after the polls failed.")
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
            raise PollError(CONNECTING, 503)
        return self.guild

    async def config(self) -> Config:
        values = await self.settings.all()
        return Config(
            where=zone(values["timezone"]) or UTC, who=values["who"],
            need_role_id=values["need_role_id"] if values["who"] == "role" else 0,
            keep=min(max(values["keep_days"], 1), 365) * DAY,
        )

    def hold_up(self, guild, config: Config) -> str | None:
        """Why nobody can vote at the moment, or None."""
        if config.who == "role":
            role = guild.get_role(config.need_role_id) if config.need_role_id else None
            if role is None:
                return "Choose the role members need in the settings. Until then, nobody can vote."
            if role.is_default():
                return "The role members need cannot be @everyone. Until you change it, nobody can vote."
        # Installed rather than running: reloading Verifier must not let
        # everybody who is still unverified in.
        elif config.who != "always" and VERIFIER_ID in self.bot.plugins.manifests:
            return ("Verifier is installed, so nobody can vote before you decide how to combine the two. In the "
                    "settings, set \"Who can vote\" to members with a role and choose Verifier's verified role.")
        return None

    @staticmethod
    def missing(channel, *, thread: bool = False) -> list[str]:
        permissions = channel.permissions_for(channel.guild.me)
        needed = [("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("embed_links", "Embed Links")]
        if thread:
            needed.append(("create_public_threads", "Create Public Threads"))
        return [name for key, name in needed if not getattr(permissions, key)]

    def _channel(self, spec: dict, *, thread: bool = False) -> discord.TextChannel:
        channel = self._connected().get_channel(int(spec["channel_id"]))
        if not isinstance(channel, discord.TextChannel):
            raise PollError("The channel is not a text channel or no longer exists.")
        if missing := self.missing(channel, thread=thread):
            raise PollError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        return channel

    async def get(self, poll_id: int) -> dict:
        if (poll := await self.store.get(poll_id)) is None:
            raise PollError("That poll does not exist any more.", 404)
        return poll

    async def _unfinished(self, poll_id: int) -> dict:
        poll = await self.get(poll_id)
        if poll["status"] not in (OPEN, PLANNED):
            raise PollError("This poll is already over.")
        return poll

    async def tally(self, poll: dict) -> dict:
        return count(poll["spec"], await self.store.ballots(poll["id"]))

    # ----------------------------------------------------------------- voting

    async def _votable(self, member, poll_id: int) -> dict:
        """The poll, if this member can vote in it now."""
        poll = await self.get(poll_id)
        if poll["status"] in ("new", "posting", PLANNED):
            raise PollError("This poll is just being posted. Try again in a moment.")
        if poll["status"] != OPEN or poll["ends_at"] and poll["ends_at"] <= time.time():
            raise PollError("This poll was cancelled." if poll["status"] == CANCELLED else OVER)
        config = await self.config()
        if hold_up := self.hold_up(self._connected(), config):
            self.log.warning("Somebody could not vote. %s", hold_up)
            raise PollError("Nobody can vote at the moment. Please tell the server's staff.", 403)
        own, spec = {role.id for role in member.roles}, poll["spec"]
        if member.pending:
            raise PollError("Accept the server's rules in Discord first.", 403)
        if config.need_role_id and config.need_role_id not in own:
            raise PollError(f"You need the role <@&{config.need_role_id}> to vote.", 403)
        if spec["roles"] and not own & set(map(int, spec["roles"])):
            raise PollError(f"You need the role {' or '.join(f'<@&{role}>' for role in spec['roles'])} to vote.", 403)
        joined = member.joined_at.timestamp() if member.joined_at else time.time()
        if time.time() - joined < spec["member_days"] * DAY:
            raise PollError("Only members who have been on this server for "
                            f"{messages.many(spec['member_days'], 'day')} can vote.", 403)
        return poll

    @staticmethod
    def _weight(member, spec: dict) -> int:
        own = {role.id for role in member.roles}
        return max((entry["votes"] for entry in spec["weights"] if int(entry["role_id"]) in own), default=1)

    async def press(self, member, poll_id: int, answer: int) -> str:
        """The button of an answer. Pressing the same one again takes the vote back."""
        async with self._votes:
            poll = await self._votable(member, poll_id)
            if not direct(poll["spec"]):
                raise PollError("This poll has changed. Press Vote below it.")
            if await self.store.own(poll_id, member.id) == [answer]:
                return await self._clear(poll, member)
            return await self._cast(poll, member, [answer]) + "\n-# Press the same button again to take it back."

    async def vote(self, member, poll_id: int, choices: list[int]) -> str:
        """Several answers, or a ranking with the favourite first. Replaces an earlier vote."""
        async with self._votes:
            return await self._cast(await self._votable(member, poll_id), member, choices)

    async def clear(self, member, poll_id: int) -> str:
        async with self._votes:
            poll = await self.get(poll_id)
            # Also for members who could not vote any more: it is their vote.
            if poll["status"] != OPEN or poll["ends_at"] and poll["ends_at"] <= time.time():
                raise PollError(OVER)
            return await self._clear(poll, member)

    async def _clear(self, poll: dict, member) -> str:
        """Needs `_votes`."""
        if not await self.store.own(poll["id"], member.id):
            raise PollError("You have not voted in this poll.")
        await self.store.unvote(poll["id"], member.id)
        await self._count_changed(poll)
        return "↩️ Your vote is taken back. You can vote again until the poll ends."

    async def _cast(self, poll: dict, member, choices: list[int]) -> str:
        """Needs `_votes`."""
        spec, known = poll["spec"], {option["id"] for option in answers(poll["spec"])}
        if not choices or len(set(choices)) != len(choices) or not known.issuperset(choices):
            raise PollError("One of these answers was removed in the meantime. Vote again.")
        if len(choices) > most(spec) and spec["kind"] != "rank":
            raise PollError(f"You can choose up to {most(spec)}.")
        weight = self._weight(member, spec)
        await self.store.vote(poll["id"], member.id, choices, weight)
        await self._count_changed(poll)
        counted = f" It counts {weight} times." if weight > 1 else ""
        # The message shows a result that everybody may see.
        tally = await self.tally(poll) if spec["results"] == "voted" else None
        return messages.fitted(lambda longest: f"✅ {messages.own_vote(spec, choices, longest)}{counted}" + (
            f"\n\n{messages.result(poll, tally, longest)}" if tally else ""))

    async def ballot(self, member, poll_id: int, order: list[int] | None = None):
        """What to show a member who votes with a menu. `order` is a ranking that is not finished yet."""
        poll = await self._votable(member, poll_id)
        spec, own = poll["spec"], await self.store.own(poll_id, member.id)
        if direct(spec):
            raise PollError("This poll has changed. Use the buttons below it.")
        if spec["kind"] == "choice":
            return messages.ballot(poll, own)
        known = {option["id"] for option in spec["options"]}
        text, view = messages.ranking(poll, [one for one in dict.fromkeys(order or []) if one in known], bool(own))
        if own and not order:
            text = messages.fitted(lambda longest: f"{messages.own_vote(spec, own, longest)}\n\nTo change it, choose "
                                                   "again. Until you save, your vote stays as it is.")
        return text, view

    async def mine(self, member, poll_id: int):
        """A member's own vote, and the result if they may see it."""
        poll, own = await self.get(poll_id), await self.store.own(poll_id, member.id)
        seen = messages.visible(poll, bool(own))
        tally = await self.tally(poll) if seen else None
        hidden = poll["status"] == OPEN and not seen

        def text(longest: int) -> str:
            first = messages.own_vote(poll["spec"], own, longest) if own else "You have not voted in this poll."
            later = "You see the result as soon as you have voted." if (
                poll["spec"]["results"] == "voted") else "The result is shown when the poll is over."
            return "\n\n".join([first, *([messages.result(poll, tally, longest)] if seen else []),
                                *([later] if hidden else [])])

        return messages.fitted(text), messages.taking_back(poll) if own and poll["status"] == OPEN else None

    async def who(self, member, poll_id: int) -> str:
        poll = await self.get(poll_id)
        if poll["spec"]["privacy"] != "public":
            raise PollError("This poll does not show who voted.", 403)
        if not messages.visible(poll, bool(await self.store.own(poll_id, member.id))):
            raise PollError("You can see this after you have voted." if poll["spec"]["results"] == "voted"
                            else "You can see this when the poll is over.", 403)
        return messages.voters(poll, await self.store.voters(poll_id))

    async def may_add(self, member, poll_id: int) -> dict:
        """The poll, if this member can add an answer to it."""
        poll = await self._votable(member, poll_id)
        if not poll["spec"]["suggest"]:
            raise PollError("Members cannot add answers to this poll.", 403)
        if await self.store.has_added(poll_id, member.id):
            raise PollError("You have already added an answer to this poll.")
        return poll

    async def add_answer(self, member, poll_id: int, text: str) -> str:
        if await objects(self.bot, text, self.log):
            raise PollError("This server's filters do not allow that answer.", 403)
        async with self._lock, self._votes:
            poll = await self.may_add(member, poll_id)
            spec = poll["spec"]
            option = {"id": None, "text": member_answer(spec, text), "by": str(member.id)}
            add_id(spec, option)
            spec["options"].append(option)
            await self.store.note_added(poll_id, member.id)
            await self.store.change(poll_id, spec=spec)
            await self._count_changed(poll)
        return f"✅ **{messages.plain(option['text'])}** is added. In a moment, you can vote for it."

    async def _count_changed(self, poll: dict):
        await self.store.change(poll["id"], stale=True)
        if not poll["stale"]:
            self.wake()

    async def member_left(self, user_id: int):
        """Votes count while their voters are here. After the end, the result stays as it was."""
        for poll_id in await self.store.of_member(user_id):
            async with self._votes:
                poll = await self.store.get(poll_id)
                if poll and poll["status"] == OPEN:
                    await self.store.unvote(poll_id, user_id)
                    await self._count_changed(poll)

    # ------------------------------------------------------------------ clock

    async def tick(self, now: float | None = None) -> float:
        """Do everything that is due. Returns how many seconds to wait before the next look."""
        fixed = now
        if self.guild is None:
            return TICK
        for found in await self.store.waiting():
            async with self._lock:
                if self.stopping or self.guild is None:
                    return TICK
                # It may have been changed or deleted while another one was handled.
                if poll := await self.store.get(found["id"]):
                    await self._look_after(poll, fixed or time.time())
        now = fixed or time.time()
        if now >= self._clean_at:
            self._clean_at = now + CLEAN
            async with self._lock:
                for poll_id in await self.store.old(int(now - (await self.config()).keep)):
                    await self._delete(poll_id)
        moments = [now + TICK]
        for poll in await self.store.waiting():
            if poll["status"] == PLANNED:
                moments.append(max(poll["starts_at"], self._post_at.get(poll["id"], 0)))
            if poll["status"] == OPEN and poll["ends_at"]:
                moments.append(poll["ends_at"])
            if poll["announce"]:
                moments.append(self._tell_at.get(poll["id"], now))
            if poll["stale"]:
                moments.append(self._redraw_at.get(poll["id"], now))
        return min(max(min(moments) - now, 0.5), TICK)

    async def _look_after(self, poll: dict, now: float):
        if poll["status"] == PLANNED and max(poll["starts_at"], self._post_at.get(poll["id"], 0)) <= now:
            await self._post_planned(poll, now)
        elif poll["status"] == OPEN and poll["ends_at"] and poll["ends_at"] <= now:
            await self._close(poll, ENDED, now, again=True)
        await self._show(poll["id"], now)

    async def _show(self, poll_id: int, now: float):
        """Bring Discord up to date, unless it refused or was updated a moment ago."""
        poll = await self.get(poll_id)
        if poll["announce"] and self._tell_at.get(poll_id, 0) <= now:
            await self._announce(poll, now)
        if poll["stale"] and self._redraw_at.get(poll_id, 0) <= now:
            await self._redraw(poll, now)

    async def _post_planned(self, poll: dict, now: float):
        """Nobody is there to read an error, so the page shows it."""
        poll_id = poll["id"]
        # Before sending, so that trouble with the database cannot make the bot post again and again.
        await self.store.change(poll_id, status="posting")
        try:
            await self._publish(poll, self._channel(poll["spec"], thread=poll["spec"]["thread"]), now)
        except Exception as error:
            self._post_at[poll_id] = now + RETRY
            await self._failed(poll, "The poll is not posted yet.", error)
            await self.store.change(poll_id, status=PLANNED)
            return
        self._post_at.pop(poll_id, None)

    async def _close(self, poll: dict, status: str, now: float, *, again: bool):
        """`again` plans the next one of a poll that repeats."""
        poll_id, spec, guild, next_id = poll["id"], poll["spec"], self._connected(), None
        staffs = {**spec, "options": [option for option in spec["options"] if not option["by"]]}
        async with self._votes:
            if again and spec["repeat"]:
                # What members added belongs to this one only. An hour's leeway, because a poll that runs until the
                # next one starts closes a moment after that.
                starts_at = following(poll["starts_at"], spec["repeat"], (await self.config()).where, now - HOUR)
                next_id = await self.store.add(staffs, "new", poll["author_id"], int(now), starts_at)
            anonymous = spec["privacy"] == "anonymous"
            if anonymous and len(staffs["options"]) != len(spec["options"]):
                await self.store.change(poll_id, spec={
                    **spec, "options": [{**option, "by": ""} for option in spec["options"]]})
            gone = [vote["user_id"] for vote in await self.store.voters(poll_id)
                    if guild.get_member(vote["user_id"]) is None]
            await self.store.close(poll_id, status, int(now), announce=status == ENDED and spec["announce"],
                                   without=gone, forget=anonymous, next_id=next_id)
        for times in (self._post_at, self._tell_at, self._redraw_at):
            times.pop(poll_id, None)

    async def _announce(self, poll: dict, now: float):
        poll_id = poll["id"]
        # Before sending, so that trouble with the database cannot make the bot post again and again.
        await self.store.change(poll_id, announce=False)
        try:
            channel, message = self._channel(poll["spec"]), messages.announcement(poll, await self.tally(poll))
            if poll["message"] and channel.permissions_for(channel.guild.me).read_message_history:
                message["reference"] = discord.MessageReference(
                    message_id=int(poll["message"].split()[1]), channel_id=channel.id, guild_id=channel.guild.id,
                    fail_if_not_exists=False)
            await self._send(channel, **message)
        except Exception as error:
            self._tell_at[poll_id] = now + RETRY
            await self._failed(poll, "The result is not announced yet.", error)
            await self.store.change(poll_id, announce=True)
            return
        self._tell_at.pop(poll_id, None)
        await self.store.change(poll_id, problem="")

    async def _failed(self, poll: dict, what: str, error: Exception):
        expected = isinstance(error, PollError)
        problem = f"{what} {error.message if expected else UNKNOWN}"
        if not expected:
            self.log.error("Poll %s: %s", poll["id"], what, exc_info=error)
        elif problem != poll["problem"]:
            self.log.warning("Poll %s: %s", poll["id"], problem)
        await self.store.change(poll["id"], problem=problem)

    async def _redraw(self, poll: dict, now: float):
        poll_id, channel = poll["id"], None
        self._redraw_at[poll_id] = now + REDRAW
        # Before asking Discord, so that a vote in the meantime is not overlooked.
        await self.store.change(poll_id, stale=False)
        if poll["message"]:
            channel_id, message_id = map(int, poll["message"].split())
            channel = self._connected().get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            await channel.get_partial_message(message_id).edit(
                embed=messages.card(poll, await self.tally(poll)), view=messages.buttons(poll))
        except discord.NotFound:
            await self._message_gone(poll["message"])
        except TROUBLE as error:
            self.log.warning("The message of poll %s could not be updated: %s", poll_id, type(error).__name__)
            self._redraw_at[poll_id] = now + RETRY
            await self.store.change(poll_id, stale=True)

    async def _message_gone(self, message: str):
        self._posted.discard(int(message.split()[1]))
        await self.store.message_gone(message)

    async def messages_deleted(self, channel_id: int, message_ids):
        for message_id in self._posted.intersection(message_ids):
            await self._message_gone(f"{channel_id} {message_id}")

    @staticmethod
    async def _send(channel, *, picture: bool = False, **message):
        try:
            return await channel.send(**message)
        except discord.Forbidden:
            raise PollError(f"Discord does not let the bot post in #{channel.name}.", 403) from None
        except discord.HTTPException as error:
            hint = " Check the address of the picture." if error.status == 400 and picture else ""
            raise PollError(f"Discord did not take the message (error {error.status}).{hint}", 502) from None
        except (OSError, TimeoutError):
            raise PollError("Discord could not be reached.", 502) from None

    # --------------------------------------------------------------- changing

    def _check_roles(self, spec: dict, before: dict | None):
        """Roles must exist, unless the poll already had them."""
        def used(one: dict) -> set[str]:
            return {*one["roles"], *(entry["role_id"] for entry in one["weights"]),
                    *({one["mention"]} - set(MENTIONS))}

        guild = self._connected()
        for role_id in used(spec) - (used(before) if before else set()):
            if int(role_id) == guild.id or guild.get_role(int(role_id)) is None:
                raise PollError("That role does not exist.")

    async def _end_of(self, spec: dict, starts_at: int, opened_at: int) -> int | None:
        """When a poll ends. One that repeats makes room for the next one, unless it was posted very late."""
        if not spec["length"]:
            return None
        ends_at = opened_at + spec["length"] * 60
        if spec["repeat"]:
            where = (await self.config()).where
            ends_at = min(ends_at, following(starts_at, spec["repeat"], where, opened_at + spec["length"] * 30))
        return ends_at

    async def create(self, values, starts_at=None, author_id: int = 0) -> dict:
        """Post a poll right away, or plan it if it has a start."""
        spec, now = check(values), time.time()
        number_options(spec, None)
        if starts_at is not None:
            starts_at = check_start(starts_at, now)
        async with self._lock:
            if hold_up := self.hold_up(self._connected(), await self.config()):
                raise PollError(hold_up)
            channel = self._channel(spec, thread=spec["thread"])
            self._check_roles(spec, None)
            if await self.store.running() >= MAX_OPEN:
                raise PollError(f"There can be at most {MAX_OPEN} running and planned polls.")
            poll_id = await self.store.add(
                spec, "new" if starts_at is None else PLANNED, author_id, int(now), starts_at or int(now))
            if starts_at is None:
                try:
                    await self._publish(await self.get(poll_id), channel, now)
                except Exception:
                    await self.store.delete(poll_id)
                    raise
            poll = await self.get(poll_id)
        self.wake()
        return {"id": str(poll_id), "question": spec["question"], "channel": channel.name, "starts_at": starts_at,
                "ends_at": poll["ends_at"]}

    async def _publish(self, poll: dict, channel, now: float):
        """Post a poll for the first time."""
        poll_id, spec, opened_at = poll["id"], poll["spec"], int(now)
        poll = {**poll, "status": OPEN, "opened_at": opened_at,
                "ends_at": await self._end_of(spec, poll["starts_at"], opened_at)}
        posted = await self._post(poll, channel, spec["mention"])
        try:
            await self.store.change(poll_id, status=OPEN, message=f"{channel.id} {posted.id}", opened_at=opened_at,
                                    ends_at=poll["ends_at"], problem="")
        except Exception:
            with contextlib.suppress(*TROUBLE):
                await posted.delete()
            raise
        self._posted.add(posted.id)
        if spec["thread"]:
            try:
                await posted.create_thread(name=spec["question"][:100])
            except TROUBLE as error:
                self.log.warning("No thread could be opened for poll %s: %s", poll_id, type(error).__name__)

    async def _post(self, poll: dict, channel, mention: str):
        return await self._send(
            channel, picture=bool(poll["spec"]["image"]), embed=messages.card(poll, await self.tally(poll)),
            view=messages.buttons(poll), **messages.notify(mention))

    async def save(self, poll_id: int, values, starts_at=None) -> dict:
        """Change a poll that is planned or running. Votes stay, except those for answers that are removed."""
        spec, now = check(values), time.time()
        async with self._lock:
            poll = await self._unfinished(poll_id)
            before, planned = poll["spec"], poll["status"] == PLANNED
            number_options(spec, before, values.get("next"))
            changes = {}
            if planned and starts_at != poll["starts_at"]:
                changes["starts_at"] = check_start(starts_at, now)
            if spec["channel_id"] != before["channel_id"]:
                if poll["message"] and self._channel_of(poll) is not None:
                    raise PollError("A poll stays in its channel. Cancel it and create a new one instead.")
                self._channel(spec)
            self._check_roles(spec, before)
            if not planned and (spec["length"], spec["repeat"]) != (before["length"], before["repeat"]):
                changes["ends_at"] = await self._end_of(spec, poll["starts_at"], poll["opened_at"])
                if changes["ends_at"] and changes["ends_at"] <= now:
                    raise PollError("With that length, the poll would be over already. Use End now instead.")
            async with self._votes:
                # Members may have voted or added answers while the page was open.
                if await self.store.voters(poll_id):
                    for key, name in FIXED.items():
                        if spec[key] != before[key]:
                            raise PollError(f"Members have voted already, so {name} cannot be changed.")
                removed = {option["id"] for option in before["options"]} - {option["id"] for option in spec["options"]}
                await self.store.change(poll_id, spec=spec, stale=not planned, problem="", **changes)
                if removed:
                    await self.store.drop_answers(poll_id, removed)
            self._redraw_at.pop(poll_id, None)
            self._post_at.pop(poll_id, None)
            await self._show(poll_id, now)
        self.wake()
        return {"id": str(poll_id), "question": spec["question"]}

    async def post_now(self, poll_id: int) -> str:
        """Post a planned poll before its time, or one again whose message was deleted, which notifies nobody."""
        async with self._lock:
            poll, now = await self._unfinished(poll_id), time.time()
            channel = self._channel(poll["spec"], thread=poll["spec"]["thread"] and poll["status"] == PLANNED)
            if poll["status"] == PLANNED:
                await self._publish(poll, channel, now)
                self._post_at.pop(poll_id, None)
            else:
                if poll["message"] and self._channel_of(poll) is not None:
                    raise PollError("The poll's message is still there.")
                posted = await self._post(poll, channel, "none")
                await self.store.change(poll_id, message=f"{channel.id} {posted.id}", stale=True)
                self._posted.add(posted.id)
        self.wake()
        return channel.name

    async def end(self, poll_id: int) -> dict:
        """Close a poll now and announce the result."""
        async with self._lock:
            poll, now = await self.get(poll_id), time.time()
            if poll["status"] != OPEN:
                raise PollError("Only a poll that is running can be ended.")
            await self._close(poll, ENDED, now, again=True)
            await self._show(poll_id, now)
            poll = await self.get(poll_id)
            answer = {"question": poll["spec"]["question"], "problem": poll["problem"] or None,
                      "result": messages.outcome(poll["spec"], await self.tally(poll), show=str)}
        self.wake()
        return answer

    async def cancel(self, poll_id: int) -> str:
        """Call a poll off without a result. One that is only planned disappears."""
        async with self._lock:
            poll, now = await self._unfinished(poll_id), time.time()
            self._connected()
            if poll["status"] == PLANNED:
                await self._delete(poll_id)
            else:
                await self._close(poll, CANCELLED, now, again=False)
                await self._show(poll_id, now)
        self.wake()
        return poll["spec"]["question"]

    async def delete(self, poll_id: int) -> str:
        """Forget a poll that is over. Its messages stay."""
        async with self._lock:
            poll = await self.get(poll_id)
            if poll["status"] not in (ENDED, CANCELLED):
                raise PollError("End or cancel the poll before you delete it.")
            await self._delete(poll_id)
        return poll["spec"]["question"]

    async def _delete(self, poll_id: int):
        if (poll := await self.store.get(poll_id)) and poll["message"]:
            self._posted.discard(int(poll["message"].split()[1]))
        await self.store.delete(poll_id)
        for times in (self._post_at, self._tell_at, self._redraw_at):
            times.pop(poll_id, None)

    # ---------------------------------------------------------------- reading

    def _channel_of(self, poll: dict):
        return self.guild.get_channel(int(poll["spec"]["channel_id"])) if self.guild else None

    def _person(self, user_id: int) -> dict:
        member = self.guild.get_member(user_id) if self.guild else None
        return {"id": str(user_id), "name": member.display_name if member else f"User {user_id}",
                "present": member is not None}

    @staticmethod
    def _usual(item) -> str:
        return str(item.id) if item is not None else ""

    async def options(self) -> dict:
        """What can be chosen for a poll."""
        guild = self._connected()
        everyone = guild.me.guild_permissions.mention_everyone
        return {
            # Only what exists: the form would otherwise show a deleted channel or role.
            "usual": {
                "channel_id": self._usual(guild.get_channel(await self.settings.get("default_channel_id"))),
                "mention": self._usual(guild.get_role(await self.settings.get("default_role_id"))) or "none",
            },
            "channels": [
                {"id": str(channel.id), "name": channel.name, "category": category.name if category else "",
                 "missing": self.missing(channel), "threads": not self.missing(channel, thread=True)}
                for category, channels in guild.by_category() for channel in channels
                if isinstance(channel, discord.TextChannel)
            ],
            "roles": [{"id": str(role.id), "name": role.name, "mentionable": role.mentionable or everyone}
                      for role in sorted(guild.roles, reverse=True) if not role.is_default()],
            "everyone": everyone,
        }

    def _trouble(self, poll: dict) -> str | None:
        """What is or will be in the way of this poll."""
        if poll["status"] not in (OPEN, PLANNED) or self.guild is None:
            return poll["problem"] or None
        spec, planned = poll["spec"], poll["status"] == PLANNED
        try:
            self._channel(spec, thread=planned and spec["thread"])
        except PollError as error:
            return error.message
        if poll["problem"]:
            return poll["problem"]
        if not planned and not poll["message"]:
            return "The message was deleted in Discord, so nobody can vote. Post it again, or end the poll."
        if spec["roles"] and all(self.guild.get_role(int(role)) is None for role in spec["roles"]):
            return "The roles that members need no longer exist, so nobody can vote."
        return None

    async def overview(self) -> dict:
        guild, counts, config = self.guild, await self.store.counts(), await self.config()
        polls = []
        for poll in await self.store.all():
            if poll["status"] in ("new", "posting"):
                continue
            channel = self._channel_of(poll)
            options = [{**option, "by": self._person(int(option["by"]))["name"] if option["by"] else ""}
                       for option in poll["spec"]["options"]]
            polls.append({
                **{key: poll[key] for key in ("status", "starts_at", "opened_at", "ends_at", "closed_at")},
                "id": str(poll["id"]), "spec": {**poll["spec"], "options": options},
                "voters": counts.get(poll["id"], 0),
                "author": self._person(poll["author_id"])["name"] if poll["author_id"] else "Dashboard",
                "channel": channel.name if channel else None, "posted": bool(poll["message"] and channel),
                "problem": self._trouble(poll),
            })
        name = await self.settings.get("timezone")
        return {
            "connected": guild is not None, "polls": polls, "limits": {**LIMITS, "open": MAX_OPEN},
            "hold_up": self.hold_up(guild, config) if guild else None,
            "repeats": [{"days": days, "name": name} for days, name in REPEATS.items()],
            "zone_problem": None if zone(name) else
            "The time zone in the settings does not exist, so UTC is used. Use a name such as Europe/Berlin.",
        }

    async def results(self, poll_id: int) -> dict:
        """The result so far. Staff see it on the page, also while members do not."""
        poll = await self.get(poll_id)
        tally, texts = await self.tally(poll), messages.names(poll["spec"])
        return {
            "voters": tally["voters"], "total": tally["total"], "average": tally["average"],
            "outcome": messages.outcome(poll["spec"], tally, show=str, running=poll["status"] == OPEN),
            "rows": [{"id": one, "text": texts[one], "points": tally["points"][one], "share": tally["share"][one],
                      "won": one in tally["winners"]} for one in tally["order"]],
            "rounds": [{"points": [{"text": texts[one], "points": points}
                                   for one, points in sorted(found["points"].items(), key=lambda item: -item[1])],
                        "out": [texts[one] for one in found["out"]]} for found in tally["rounds"]],
        }

    async def people(self, poll_id: int, offset: int) -> dict:
        """Who voted for what. Never for anonymous polls."""
        poll = await self.get(poll_id)
        if poll["spec"]["privacy"] == "anonymous":
            raise PollError("This poll is anonymous.", 403)
        votes, texts = await self.store.voters(poll_id), messages.names(poll["spec"])
        return {"total": len(votes), "offset": offset, "size": PAGE, "people": [
            {**self._person(vote["user_id"]), "weight": vote["weight"],
             "choices": [texts[one] for one in vote["choices"] if one in texts]}
            for vote in votes[offset:offset + PAGE]]}

    async def running(self, member) -> list[dict]:
        """The polls a member can see, for `/polls`. Those that end first come first."""
        guild, voted, found = self._connected(), await self.store.of_member(member.id), []
        for poll in await self.store.all():
            channel = self._channel_of(poll)
            if poll["status"] == OPEN and poll["message"] and channel is not None and (
                    channel.permissions_for(member).view_channel):
                found.append({**poll, "voted": poll["id"] in voted,
                              "link": f"https://discord.com/channels/{guild.id}/{poll['message'].replace(' ', '/')}"})
        return sorted(found, key=lambda poll: poll["ends_at"] or float("inf"))
