"""The questions, when they are asked, and who answers. Commands, buttons and the page share this."""

import asyncio
import contextlib
import math
import time
import weakref
from dataclasses import replace
from datetime import date

import discord

from . import messages, neighbour, schedule
from .auto_setup import POWERS, nice
from .errors import QotdError
from .library import LIBRARY, parse
from .store import FILTERS, Store, key_of

TICK = 20                # The longest wait before looking at the clock again.
RETRY = 5 * 60
LATE = 3600              # After that, a question is left out. Otherwise several could come at once.
DAY = 24 * 3600
PAGE = 25
MAX_QUESTIONS, MIN_TEXT, MAX_TEXT, MAX_CATEGORY = 3000, 5, 300, 40
MIN_ANSWERS, MAX_ANSWERS, MAX_ANSWER = 2, 10, 55        # What a poll in Discord can have.
MAX_REASON, MAX_SEARCH, MAX_PAUSE = 500, 100, 365
MAX_MILESTONES = 3
MAX_WAITING = 200
CATCH_UP = 1000          # Messages to read after a restart.
GENERAL, MEMBERS = "General", "From members"
FAILURES = (discord.HTTPException, OSError, TimeoutError)
MARKS = "-*•–"


def text(value, label: str, most: int, least: int = 0) -> str:
    if not isinstance(value, str):
        raise QotdError(f"{label} must be text.")
    value = messages.one_line(value)
    if len(value) > most:
        raise QotdError(f"{label} can have at most {most} characters.")
    if len(value) < least:
        raise QotdError(f"{label} needs at least {least} characters.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise QotdError(f"{label} contains characters that cannot be saved.") from None
    return value


def check(question, category=GENERAL, answers=()) -> dict:
    """A question that can be saved."""
    if not isinstance(answers, (list, tuple)):
        raise QotdError("The answers must be a list.")
    found = [text(answer, "An answer", MAX_ANSWER) for answer in answers]
    found = list(dict.fromkeys(filter(None, found)))
    if found and not MIN_ANSWERS <= len(found) <= MAX_ANSWERS:
        raise QotdError(f"Give {MIN_ANSWERS} to {MAX_ANSWERS} different answers to vote for, or none.")
    return {"text": text(question, "The question", MAX_TEXT, MIN_TEXT), "answers": found,
            "category": text(category, "The category", MAX_CATEGORY) or GENERAL}


def read_milestones(value: str) -> list[int]:
    parts = value.replace(",", " ").replace(";", " ").split()
    if len(parts) > MAX_MILESTONES or any(not (part.isascii() and part.isdigit()) or not 2 <= int(part[:6]) <= 9999
                                          for part in parts):
        raise QotdError(f"Milestones are up to {MAX_MILESTONES} numbers from 2 to 9999, such as 7, 30, 100.")
    return sorted({int(part) for part in parts})


class QotdService:
    def __init__(self, plugin):
        self.bot, self.log, self.settings = plugin.bot, plugin.log, plugin.settings
        self.store = Store(plugin.ctx.db)
        self.forms = weakref.WeakSet()       # Open forms, which must not answer after a reload.
        self.stopping = False
        self.post: dict | None = None        # The newest question in Discord.
        self._answered: set[int] = set()     # Who has answered it.
        self._retry_at = 0.0
        self._lock = asyncio.Lock()          # Held while something is posted or the questions change.
        self._counting = asyncio.Lock()
        self._changed = asyncio.Event()      # Wakes the clock when something may be due sooner.
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._tasks: set[asyncio.Task] = set()

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()
        await self._load_post()

    async def _load_post(self):
        self.post = next(iter(await self.store.latest()), None)
        self._answered = await self.store.answered(self.post["id"]) if self.post else set()

    def begin(self):
        self._background(self._run())

    def _background(self, work):
        task = asyncio.create_task(work, name="qotd-background")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def stop(self):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        for form in list(self.forms):
            form.stop()
        try:
            await asyncio.wait_for(self._idle.wait(), 5)
        except TimeoutError:
            self.log.warning("Stopped while a request was still running.")
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise QotdError("The plugin is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    async def quietly(self, work):
        """For work in the background, which nobody waits for."""
        try:
            return await self.busy(work)
        except Exception as error:
            if not self.stopping and not isinstance(error, QotdError):
                self.log.exception("Background work failed.")

    def wake(self):
        self._changed.set()

    async def _run(self):
        await self.bot.wait_until_ready()
        await self.quietly(self.catch_up())
        while not self.stopping:
            self._changed.clear()
            await self.quietly(self.tick())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), TICK)

    # ---------------------------------------------------------------- Discord

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise QotdError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    @staticmethod
    def missing(channel, *, threads: bool = False, polls: bool = False) -> list[str]:
        permissions = channel.permissions_for(channel.guild.me)
        needed = ["view_channel", "send_messages", "embed_links"]
        if threads and not isinstance(channel, discord.ForumChannel):
            needed.append("create_public_threads")
        if polls:
            needed.append("send_polls")
        names = {"send_polls": "Create Polls"}
        return [names.get(name, nice(name)) for name in needed if not getattr(permissions, name)]

    async def _channel(self):
        """The channel for questions, which works for the question itself."""
        channel_id = await self.settings.get("channel_id")
        if not channel_id:
            raise QotdError("Choose a channel for questions in the settings first.")
        channel = self._connected().get_channel(channel_id)
        if not isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
            raise QotdError("The channel for questions no longer exists or cannot be used. Choose another one.")
        if missing := self.missing(channel):
            raise QotdError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        return channel

    def _place(self, channel_id: int):
        """A channel or thread. An archived thread is not in discord.py's memory."""
        if self.guild is None or not channel_id:
            return None
        return self.guild.get_channel(channel_id) or self.guild.get_thread(channel_id)

    async def _staff_channel(self):
        channel = self._place(await self.settings.get("staff_channel_id"))
        return channel if isinstance(channel, discord.TextChannel) else None

    async def _warn(self, content: str):
        """Tell staff, if there is a channel for that."""
        if (channel := await self._staff_channel()) is not None:
            with contextlib.suppress(*FAILURES):
                await channel.send(embed=messages.warning(content), allowed_mentions=messages.NO_MENTIONS)

    def url(self, channel_id: int, message_id: int) -> str:
        return f"https://discord.com/channels/{self.guild.id}/{channel_id}/{message_id}" if self.guild else ""

    async def is_staff(self, member) -> bool:
        permissions = member.guild_permissions
        if permissions.administrator or permissions.manage_guild:
            return True
        role_id = await self.settings.get("staff_role_id")
        return bool(role_id) and any(role.id == role_id for role in member.roles)

    # --------------------------------------------------------------- schedule

    async def _plan(self) -> tuple[schedule.Plan, object, str]:
        """The plan, its time zone, and a text that differs when somebody changes either."""
        get = self.settings.get
        days = await get("repeat") == "days"
        plan = schedule.Plan(
            times=schedule.read_times(await get("times")),
            weekdays=() if days else schedule.read_weekdays(await get("weekdays")),
            days=days, every=max(1, min(schedule.MAX_EVERY, await get("every"))))
        where = schedule.read_zone(await get("timezone"))
        return plan, where, f"{plan.times} {plan.weekdays} {plan.days} {plan.every} {where}"

    async def _clock(self, now: float) -> tuple[dict, schedule.Plan, object]:
        """When the next question is due. Worked out anew when somebody has changed the schedule."""
        plan, where, signature = await self._plan()
        clock = await self.store.recall("clock")
        if clock is None or clock["signature"] != signature:
            plan = schedule.begin(plan, where, now)
            clock = {"signature": signature, "start": plan.start.isoformat(),
                     "next_at": schedule.following(plan, where, now)}
            await self.store.remember("clock", clock)
            self._retry_at = 0
        else:
            plan = replace(plan, start=date.fromisoformat(clock["start"]))
        return clock, plan, where

    async def _set_next(self, clock: dict, next_at: int):
        await self.store.remember("clock", {**clock, "next_at": next_at})

    async def tick(self, now: float | None = None):
        """Ask the next question if it is due."""
        now = now or time.time()
        if self.guild is None:
            return
        async with self._lock:
            clock, plan, where = await self._clock(now)
            if (pause := await self.store.recall("pause")) is not None:
                if not pause["until"] or now < pause["until"]:
                    return
                await self._end_pause(clock, plan, where, now)
                return
            due = clock["next_at"]
            if due > now or self._retry_at > now:
                return
            # Before posting, so that trouble with the database cannot make the bot post again and again.
            await self._set_next(clock, schedule.following(plan, where, now))
            self._retry_at = 0
            if not await self.settings.get("channel_id"):
                return
            if now - due > LATE:
                problem = await self.store.recall("problem")
                await self._note("The last question was left out, because the bot could not post it in time."
                                 + (f" {problem}" if problem and "left out" not in problem else ""))
                return
            try:
                await self._ask(now)
            except Exception as error:
                expected = isinstance(error, QotdError)
                if not expected:
                    self.log.exception("The question could not be posted.")
                await self._set_next(clock, due)
                self._retry_at = now + RETRY
                await self._note(error.message if expected else
                                 "Something went wrong. The details are in the bot's log.")

    async def _note(self, problem: str):
        """Remember what is wrong for the page, and tell staff once."""
        if problem == (await self.store.recall("problem") or ""):
            return
        await self.store.remember("problem", problem)
        if problem:
            self.log.warning("%s", problem)
            await self._warn(problem)

    async def pause(self, days: int):
        """0 is until somebody resumes."""
        if type(days) is not int or not 0 <= days <= MAX_PAUSE:
            raise QotdError(f"Pause for up to {MAX_PAUSE} days, or 0 until you resume.")
        async with self._lock:
            await self.store.remember("pause", {"until": int(time.time()) + days * DAY if days else 0})

    async def resume(self) -> int:
        """Returns when the next question is due."""
        now = time.time()
        async with self._lock:
            clock, plan, where = await self._clock(now)
            if await self.store.recall("pause") is None:
                raise QotdError("The questions are not paused.", 409)
            return await self._end_pause(clock, plan, where, now)

    async def _end_pause(self, clock: dict, plan, where, now: float) -> int:
        next_at = schedule.following(plan, where, now)
        await self._set_next(clock, next_at)
        await self.store.remember("pause", None)
        self._retry_at = 0
        return next_at

    # ----------------------------------------------------------------- asking

    async def ask(self) -> dict:
        """Ask one now. The schedule goes on as planned."""
        async with self._lock:
            return await self._ask(time.time())

    async def _order(self) -> str:
        return "order" if await self.settings.get("order") == "order" else "shuffle"

    async def _next(self) -> dict | None:
        """The next question. Starts again when all were asked, if that is wanted."""
        order = await self._order()
        for _ in range(2):
            if found := await self.store.page("upcoming", "", "", order, 0, 1):
                return found[0]
            if await self.settings.get("at_end") == "stop":
                return None
            await self.store.new_round()
        return None

    async def _ask(self, now: float) -> dict:
        channel, config = await self._channel(), await self.settings.all()
        question = await self._next()
        if question is None:
            raise QotdError("There is no question left to ask. Add some on the page.", 409)
        before = next(iter(await self.store.latest()), None)
        number = before["id"] + 1 if before else 1
        forum = isinstance(channel, discord.ForumChannel)
        in_thread = forum or config["answers_in"] == "thread"
        role = channel.guild.get_role(config["ping_role_id"]) if config["ping_role_id"] else None
        role = None if role is None or role.is_default() else role
        hint = ("" if not config["streaks"] and not in_thread else "Answer here." if forum else
                "Answer in the thread below." if in_thread else "Answer in this channel.")
        options = {
            "content": role.mention if role else None,
            "embed": messages.card(question, number, title=config["title"].strip()[:200], hint=hint,
                                   credit=config["credit"]),
            "allowed_mentions": discord.AllowedMentions(everyone=False, users=False, roles=[role] if role else False),
        }
        if view := messages.buttons(suggest=config["suggestions"] != "off", streaks=config["streaks"]):
            options["view"] = view
        name = messages.thread_name(config["thread_name"], number, question["text"])
        slow = int(config["slowmode"]) if config["slowmode"].isdigit() else 0
        try:
            if forum:
                made = await channel.create_thread(name=name, slowmode_delay=slow or None,
                                                   applied_tags=self._tags(channel, question), **options)
                place, posted = made.thread, made.message
            else:
                place, posted = channel, await channel.send(**options)
        except discord.Forbidden:
            raise QotdError(f"Discord does not let the bot post in #{channel.name}.", 403) from None
        except FAILURES:
            raise QotdError("Discord did not take the question. The bot tries again in a few minutes.",
                            502) from None
        # At once, so that a failure from here on cannot make the bot ask twice.
        await self.store.add_post(id=number, question=question["id"], text=question["text"],
                                  category=question["category"], asked_at=int(now), channel=channel.id,
                                  message=posted.id, place=place.id)
        await self.store.had_its_turn(question["id"], posted=True)
        # The question is out. Whatever goes wrong now must not look as if it was not.
        try:
            trouble = await self._follow_up(config, before, number, question, place, posted, name, slow, now)
        except Exception:
            self.log.exception("Something after posting question %s failed.", number)
            trouble = "The question is posted, but not everything that belongs to it. The details are in the bot's log."
        async with self._counting:
            await self._load_post()
        await self._note(trouble)
        if config["streaks"]:
            self._background(self.quietly(self.end_streaks(number)))
        await self._count_left(config)
        return {"number": number, "text": question["text"], "channel": channel.name,
                "url": self.url(place.id if forum else channel.id, posted.id), "problem": trouble}

    async def _follow_up(self, config: dict, before: dict | None, number: int, question: dict, place, posted,
                         name: str, slow: int, now: float) -> str:
        """The thread, the poll, the pin, and the question before. Returns what did not work."""
        trouble, channel, forum = [], place, isinstance(place, discord.Thread)
        if not forum and config["answers_in"] == "thread":
            try:
                place = await posted.create_thread(name=name, slowmode_delay=slow or None)
                await self.store.change_post(number, place=place.id)
            except FAILURES:
                trouble.append(f"No thread could be opened. The bot needs Create Public Threads in #{channel.name}. "
                               "Messages in the channel count as answers until the next question.")
        if question["answers"] and config["polls"]:
            try:
                hours = math.ceil(((await self._clock(now))[0]["next_at"] - now) / 3600)
                if await self.store.recall("pause") is not None or hours < 1:
                    hours = 24
                poll = await channel.send(poll=messages.poll(question, hours))
                await self.store.change_post(number, poll=poll.id)
            except FAILURES:
                trouble.append(f"The poll could not be posted. The bot needs Create Polls in #{channel.name}.")
        trouble += await self._tidy(config, before, place if forum else posted, forum)
        return " ".join(trouble)

    @staticmethod
    def _tags(channel, question: dict) -> list:
        """The forum's tag with the name of the category. If it insists on one, any will do."""
        tags = channel.available_tags
        found = [tag for tag in tags if tag.name.casefold() == question["category"].casefold()]
        return found[:1] or (list(tags[:1]) if channel.flags.require_tag else [])

    async def _tidy(self, config: dict, before: dict | None, posted, forum: bool) -> list[str]:
        """Pin the new question, and put the one before away."""
        trouble = []
        if config["pin"]:
            old = self._place(before["place" if forum else "channel"]) if before else None
            if old is not None:
                with contextlib.suppress(*FAILURES):      # It may be deleted.
                    await (old.edit(pinned=False) if forum
                           else old.get_partial_message(before["message"]).unpin())
            try:
                await (posted.edit(pinned=True) if forum else posted.pin())
            except FAILURES:
                trouble.append("The question could not be pinned. The bot needs "
                               f"{'Manage Threads' if forum else 'Pin Messages'}.")
        if config["lock_old"] and before and before["place"] != before["channel"]:
            try:
                thread = self._place(before["place"]) or await self.bot.fetch_channel(before["place"])
                if isinstance(thread, discord.Thread) and not thread.locked:
                    await thread.edit(locked=True, archived=True)
            except discord.NotFound:
                pass
            except FAILURES:
                trouble.append("The thread of the question before could not be closed. The bot needs Manage Threads.")
        return trouble

    async def _count_left(self, config: dict):
        left, low = (await self.store.counts())["upcoming"], config["low"]
        again = config["at_end"] != "stop"
        if left == 0 and low:
            await self._warn("That was the last question. " + (
                "From now on, they are asked again in a new order." if again and config["order"] != "order"
                else "From now on, they are asked again." if again
                else "Nothing more is asked until you add new ones or start again."))
        elif left and left == low:
            await self._warn(f"Only {left} question{'s are' if left != 1 else ' is'} left"
                             + (" before they start again." if again else "."))

    async def skip(self) -> dict:
        """Leave out the next question in this round. Returns it."""
        async with self._lock:
            if (question := await self._next()) is None:
                raise QotdError("There is no question left to skip.", 409)
            await self.store.had_its_turn(question["id"], posted=False)
            return question

    # -------------------------------------------------------------- questions

    async def _get(self, question_id: int) -> dict:
        if (question := await self.store.get(question_id)) is None:
            raise QotdError("That question does not exist any more.", 404)
        return question

    async def _room(self, more: int = 1):
        if (await self.store.counts())["all"] + more > MAX_QUESTIONS:
            raise QotdError(f"There can be at most {MAX_QUESTIONS} questions. Delete some first.")

    async def add(self, question, category=GENERAL, answers=(), *, first=False) -> dict:
        values = check(question, category, answers)
        async with self._lock:
            await self._room()
            if await self.store.same(values["text"]):
                raise QotdError("This question is there already.", 409)
            await self.store.add([{**values, "origin": "staff"}])
            found = await self.store.same(values["text"])
            if first:
                await self.store.put_first(found["id"])
            return found

    async def add_many(self, lines, category=GENERAL) -> dict:
        """One question per line, with answers after a |. A line that starts with # names the category."""
        if not isinstance(lines, str):
            raise QotdError("The questions must be text.")
        category = text(category, "The category", MAX_CATEGORY) or GENERAL
        new, known, bad, twice = [], await self.store.keys(), [], 0
        for number, line in enumerate(lines.splitlines(), start=1):
            line = line.strip()
            if line.startswith("#"):
                category = messages.excerpt(line.lstrip("# "), MAX_CATEGORY) or GENERAL
                continue
            start, _, rest = line.partition(" ")       # Lists are often numbered.
            if rest and (start in MARKS or start[-1] in ".)" and start[:-1].isdigit()):
                line = rest
            if not line:
                continue
            try:
                question, answers = parse(line)
                one = check(question, category, answers)
            except QotdError as error:
                bad.append(f"Line {number}: {error.message}")
                continue
            if (key := key_of(one["text"])) in known:
                twice += 1
                continue
            known.add(key)
            new.append({**one, "origin": "staff"})
        async with self._lock:
            await self._room(len(new))
            await self.store.add(new)
        return {"added": len(new), "known": twice, "bad": bad[:20], "more_bad": max(0, len(bad) - 20)}

    async def add_library(self, categories) -> int:
        """Ready-made questions of these categories, or all. Returns how many were new."""
        names = list(LIBRARY) if categories is None else categories
        if not isinstance(names, list) or not names or not all(
                isinstance(name, str) and name in LIBRARY for name in names):
            raise QotdError("Choose at least one of the categories.")
        async with self._lock:
            known = await self.store.keys()
            new = [{"text": question, "category": name, "answers": answers, "origin": "library"}
                   for name in dict.fromkeys(names) for question, answers in LIBRARY[name]
                   if key_of(question) not in known]
            await self._room(len(new))
            await self.store.add(new)
        return len(new)

    async def change(self, question_id: int, question, category, answers) -> dict:
        values = check(question, category, answers)
        async with self._lock:
            before = await self._get(question_id)
            same = await self.store.same(values["text"])
            if same and same["id"] != question_id:
                raise QotdError("This question is there already.", 409)
            await self.store.change(question_id, **values)
            after = await self._get(question_id)
        if before["status"] == "waiting":
            await self._draw_review(after)
        return after

    async def put_first(self, question_id: int) -> dict:
        async with self._lock:
            question = await self._get(question_id)
            if question["status"] != "ready":
                raise QotdError("Approve this question first.", 409)
            await self.store.put_first(question_id)
            return question

    async def delete(self, question_id: int):
        async with self._lock:
            if (await self._get(question_id))["status"] != "ready":
                raise QotdError("Approve or deny this question instead.", 409)
            await self.store.delete(question_id)

    async def clear(self, category: str | None):
        """Delete all questions, or those of one category. Those that wait for staff stay."""
        async with self._lock:
            await self.store.clear(category=category)

    async def start_again(self):
        async with self._lock:
            await self.store.new_round()

    async def export(self) -> str:
        """All questions, as `add_many` takes them."""
        lines, category = [], None
        for question in await self.store.everything():
            if question["category"] != category:
                category = question["category"]
                lines += [*([""] if lines else []), f"# {category}"]
            # A question that looks like a heading or a list would otherwise come back as something else.
            lines.append(" | ".join(["- " + question["text"].replace("|", "/"),
                                     *(answer.replace("|", "/") for answer in question["answers"])]))
        return "\n".join(lines)

    # ------------------------------------------------- questions by members

    async def may_suggest(self, member):
        """Raises if they may not. Called before the form opens and again when it is sent."""
        get, staff = self.settings.get, await self.is_staff(member)
        if await get("suggestions") == "off":
            raise QotdError("Questions by members are turned off.", 403)
        channel = self._place(await get("channel_id"))
        if channel is None:
            raise QotdError("Questions are not set up yet. Please tell the server's staff.")
        # Somebody who is not verified yet must not write to everybody this way.
        if not channel.permissions_for(member).view_channel:
            raise QotdError("You can suggest questions once you can see the channel for them.", 403)
        if staff:
            return
        role_id = await get("suggest_role_id")
        if role_id and all(role.id != role_id for role in member.roles):
            raise QotdError("You do not have the role that is needed to suggest questions.", 403)
        most = max(1, min(20, await get("pending")))
        if await self.store.waiting_of(member.id) >= most:
            raise QotdError(f"Staff still have to look at {most} of your questions. Please wait for that.", 429)
        if (await self.store.counts())["waiting"] >= MAX_WAITING:
            raise QotdError("Too many questions are waiting for staff right now. Please try again later.", 429)
        ready_at = (await self.store.person(member.id))["suggested_at"] + max(0, await get("cooldown")) * 60
        if (wait := ready_at - time.time()) > 0:
            raise QotdError(f"You can suggest another question in {math.ceil(wait / 60)} minutes.", 429)

    async def suggest(self, member, question: str, answers: list[str]) -> dict:
        values = check(question, MEMBERS, answers)
        said = "\n".join([values["text"], *values["answers"]])
        staff = await self.is_staff(member)
        if not staff and await neighbour.objects(self.bot, said, self.log):
            raise QotdError("The server's filters do not allow this text.", 403)
        async with self._lock:       # So that the limits hold for two forms at once.
            await self.may_suggest(member)
            await self._room()
            if await self.store.same(values["text"]):
                raise QotdError("Somebody has had this question already. Try another one.", 409)
            wait = await self.settings.get("suggestions") != "direct" and not staff
            await self.store.add([{**values, "origin": "member", "user_id": member.id,
                                   "status": "waiting" if wait else "ready"}])
            await self.store.note_suggestion(member.id)
            found = await self.store.same(values["text"])
        if wait and (channel := await self._staff_channel()) is not None:
            embed, view = messages.review(found)
            try:
                posted = await channel.send(embed=embed, view=view, allowed_mentions=messages.NO_MENTIONS)
            except FAILURES as error:
                self.log.warning("A question to check could not be posted for staff: %s", error)
            else:
                await self.store.change(found["id"], review_channel=channel.id, review_message=posted.id)
                if (now := await self.store.get(found["id"])) is None or now["status"] != "waiting":
                    # Somebody was faster on the page.
                    await self._draw_review({**(now or found), "review_channel": channel.id,
                                             "review_message": posted.id}, "Decided on the dashboard.", now is not None)
        return found

    async def decide(self, question_id: int, approve: bool, *, first=False, reason="", who: str) -> dict:
        reason = text(reason, "The reason", MAX_REASON)
        async with self._lock:
            question = await self._get(question_id)
            if question["status"] != "waiting":
                raise QotdError("Somebody has already approved this question.", 409)
            if approve:
                await self.store.change(question_id, status="ready")
                if first:
                    await self.store.put_first(question_id)
            else:
                await self.store.delete(question_id)
        outcome = f"{'✅ Approved' if approve else '❌ Denied'} by {messages.plain(who)}"
        await self._draw_review(question, outcome + (f"\n{messages.plain(reason)}" if reason else ""), approve)
        if await self.settings.get("tell") and self.guild and (member := self.guild.get_member(question["user_id"])):
            said = f"“{messages.plain(question['text'])}”"
            content = f"✅ Your question {said} was approved. Its turn will come." if approve else \
                f"❌ Your question {said} was not approved." + (f"\n> {messages.plain(reason)}" if reason else "")
            with contextlib.suppress(*FAILURES):       # They may not accept direct messages.
                await member.send(messages.excerpt(content, 2000), allowed_mentions=messages.NO_MENTIONS)
        return question

    async def _draw_review(self, question: dict, outcome: str = "", good: bool = False):
        channel = self._place(question["review_channel"])
        if channel is not None and question["review_message"]:
            embed, view = messages.review(question, outcome, good)
            with contextlib.suppress(*FAILURES):       # It may be deleted.
                await channel.get_partial_message(question["review_message"]).edit(embed=embed, view=view)

    # ---------------------------------------------------------------- answers

    def is_answer(self, message) -> bool:
        """Whether a message is written where the newest question is answered. Has to be quick."""
        post = self.post
        return (post is not None and message.channel.id == post["place"] and message.id > post["message"]
                and not message.author.bot and message.webhook_id is None
                and message.author.id not in self._answered
                and message.type in (discord.MessageType.default, discord.MessageType.reply))

    async def heard(self, member):
        """Count the first answer of a member to the newest question."""
        if not await self.settings.get("streaks"):
            return
        async with self._counting:
            post = self.post
            if post is None or member.id in self._answered:
                return
            person, number = await self.store.person(member.id), post["id"]
            goes_on = person["streak"] > 0 and person["last_post"] >= number - 1
            streak = person["streak"] + 1 if goes_on else 1
            await self.store.note_answer(member.id, number, streak)
            self._answered.add(member.id)
        if not isinstance(getattr(member, "roles", None), list):
            return      # They have left.
        if person["streak"] and not goes_on and await self.settings.get("take_roles"):
            await self._take_roles(member)
        reached = await self.milestones()
        await self._give_roles(member, streak, reached)
        if streak in reached and (place := self._place(post["place"])) is not None:
            with contextlib.suppress(*FAILURES):
                await place.send(messages.milestone(member.id, streak), allowed_mentions=messages.NO_MENTIONS)

    async def voted(self, message_id: int, user_id: int):
        """A vote in the poll of the newest question."""
        if self.post and message_id == self.post["poll"] and user_id not in self._answered and self.guild \
                and (member := self.guild.get_member(user_id)) is not None and not member.bot:
            await self.heard(member)

    async def catch_up(self):
        """Count the answers that were written while the bot was away."""
        if self.post is None or not await self.settings.get("streaks"):
            return
        if (place := self._place(self.post["place"])) is None:
            return
        try:
            async for message in place.history(limit=CATCH_UP, after=discord.Object(self.post["message"]),
                                               oldest_first=True):
                if self.is_answer(message):
                    await self.heard(message.author)
        except FAILURES as error:
            self.log.warning("Answers from before the start could not be read: %s", error)

    async def milestones(self) -> list[int]:
        try:
            return read_milestones(await self.settings.get("milestones"))
        except QotdError:
            return []

    def _cannot_give(self, role_id: int) -> str | None:
        role = self.guild.get_role(role_id)
        if role is None:
            return "A role for a milestone no longer exists. Choose another one."
        if role.is_default() or role.managed:
            return f"The bot cannot give {role.name}. Choose another role for the milestone."
        if powers := [nice(name) for name in POWERS if getattr(role.permissions, name)]:
            return f"@{role.name} cannot be a role for a milestone, because it has staff permissions: " \
                   f"{', '.join(powers)}."
        if not self.guild.me.guild_permissions.manage_roles:
            return "The bot needs Manage Roles to give roles for milestones."
        if role >= self.guild.me.top_role:
            return f"Move the bot's own role above @{role.name} in Server Settings > Roles."
        return None

    async def _reward_roles(self) -> list[int]:
        return [await self.settings.get(f"role_{number}_id") for number in range(1, MAX_MILESTONES + 1)]

    async def _give_roles(self, member, streak: int, reached: list[int]):
        """All that the streak is long enough for, so that none is missed for good."""
        for at, role_id in zip(reached, await self._reward_roles(), strict=False):
            if streak < at or not role_id or self._cannot_give(role_id) \
                    or any(role.id == role_id for role in member.roles):
                continue
            with contextlib.suppress(*FAILURES):
                await member.add_roles(self.guild.get_role(role_id), reason=f"Answered {streak} questions in a row")

    async def _take_roles(self, member):
        for role_id in await self._reward_roles():
            role = next((role for role in member.roles if role.id == role_id), None)
            if role is not None and not self._cannot_give(role_id):
                with contextlib.suppress(*FAILURES):
                    await member.remove_roles(role, reason="The streak of answers has ended")

    async def end_streaks(self, number: int):
        """After question `number` was asked: whoever did not answer the one before has lost their streak."""
        take = await self.settings.get("take_roles")
        for user_id in await self.store.broken(number):
            if self.stopping:
                return
            member = self.guild.get_member(user_id) if self.guild else None
            # Those who answer in the meantime start anew, and heard() sees to their roles.
            if take and member is not None and user_id not in self._answered:
                await self._take_roles(member)
            await self.store.end_streak(user_id, number)

    async def standing(self, member) -> dict:
        person, latest = await self.store.person(member.id), self.post["id"] if self.post else 0
        current = person["streak"] if person["last_post"] >= latest - 1 else 0
        return {"answers": person["answers"], "streak": current, "best": person["best"],
                "answered": member.id in self._answered, "open": latest > 0,
                "url": self.url(self.post["channel"], self.post["message"]) if self.post else ""}

    async def top(self, by: str, limit: int) -> list[dict]:
        """Of those who are still on the server."""
        if by not in ("streak", "answers"):
            raise QotdError("There is no such list.")
        guild, found = self._connected(), []
        for person in await self.store.top(by, self.post["id"] if self.post else 1):
            member = guild.get_member(person["user_id"])
            if member is not None and person[by]:
                found.append({**person, "name": member.display_name})
                if len(found) == limit:
                    break
        return found

    async def forget_answers(self):
        async with self._counting:
            await self.store.forget_answers()
            self._answered = set()

    # ---------------------------------------------------------------- reading

    async def notices(self) -> list[str]:
        """What is in the way, for the page and the check of Auto Setup."""
        found, get, guild = [], self.settings.get, self.guild
        counts = await self.store.counts()
        for read in (self._plan, self._read_milestones):
            try:
                await read()
            except QotdError as error:
                found.append(error.message)
        if not await get("channel_id"):
            found.append("Choose a channel for questions under Settings, or press Auto Setup. Until then, nothing is "
                         "asked.")
        elif guild is not None:
            try:
                channel = await self._channel()
                missing = self.missing(channel, threads=await get("answers_in") == "thread", polls=await get("polls"))
                if missing:
                    found.append(f"The bot needs {', '.join(missing)} in #{channel.name}.")
                role = guild.get_role(await get("ping_role_id")) if await get("ping_role_id") else None
                if await get("ping_role_id") and (role is None or role.is_default()):
                    found.append("The role to notify no longer exists or cannot be used. Choose another one.")
                elif role and not role.mentionable and not channel.permissions_for(guild.me).mention_everyone:
                    found.append(f"@{role.name} is not notified. Make the role mentionable, or give the bot Mention "
                                 "Everyone.")
            except QotdError as error:
                found.append(error.message)
        if not counts["all"] - counts["waiting"]:
            found.append("There are no questions yet. Add your own or ready-made ones under Add.")
        elif not counts["upcoming"] and await get("at_end") == "stop":
            found.append("All questions were asked. Add new ones, or press Start again.")
        staff_id = await get("staff_channel_id")
        if guild is not None and staff_id:
            channel = await self._staff_channel()
            if channel is None:
                found.append("The channel for staff no longer exists or cannot be used. Choose another one.")
            elif missing := self.missing(channel):
                found.append(f"The bot needs {', '.join(missing)} in #{channel.name}.")
        elif not staff_id and await get("suggestions") == "check":
            found.append("There is no channel for staff, so questions by members wait on this page.")
        if guild is not None:
            wrong = (self._cannot_give(role_id) for role_id in await self._reward_roles() if role_id)
            found += filter(None, wrong)
        if problem := await self.store.recall("problem"):
            found.append(problem)
        return list(dict.fromkeys(found))

    async def _read_milestones(self):
        read_milestones(await self.settings.get("milestones"))

    async def when(self) -> dict:
        """The schedule in words, and when the next question comes."""
        pause = await self.store.recall("pause")
        found = {"next_at": None, "summary": "", "zone": "", "paused": pause is not None,
                 "until": (pause or {}).get("until") or None}
        try:
            async with self._lock:
                clock, plan, where = await self._clock(time.time())
        except QotdError:
            return found
        ready = pause is None and bool(await self.settings.get("channel_id"))
        return {**found, "summary": schedule.describe(plan), "zone": str(where),
                "next_at": clock["next_at"] if ready else None}

    async def upcoming(self, limit: int) -> list[dict]:
        return await self.store.page("upcoming", "", "", await self._order(), 0, limit)

    async def overview(self) -> dict:
        known = await self.store.keys()
        posts = await self.store.latest(10)
        answers = [len(await self.store.answered(post["id"])) for post in posts]
        return {
            "connected": self.guild is not None, "notices": await self.notices(), "when": await self.when(),
            "channel": bool(await self.settings.get("channel_id")), "counts": await self.store.counts(),
            "categories": [{"name": name, "count": count} for name, count in await self.store.categories()],
            "posts": [{"number": post["id"], "text": post["text"], "asked_at": post["asked_at"], "answers": count,
                       "url": self.url(post["channel"] if self._is_text(post) else post["place"], post["message"])}
                      for post, count in zip(posts, answers, strict=True)],
            "library": [{"name": name, "count": len(questions),
                         "new": sum(key_of(question) not in known for question, _ in questions)}
                        for name, questions in LIBRARY.items()],
            "limits": {"text": MAX_TEXT, "category": MAX_CATEGORY, "answer": MAX_ANSWER, "answers": MAX_ANSWERS,
                       "reason": MAX_REASON, "search": MAX_SEARCH, "questions": MAX_QUESTIONS, "pause": MAX_PAUSE},
        }

    def _is_text(self, post: dict) -> bool:
        """The first message of a forum's post is in the post, not in the forum."""
        return not isinstance(self._place(post["channel"]), discord.ForumChannel)

    def describe(self, question: dict) -> dict:
        """For the page."""
        member = self.guild.get_member(question["user_id"]) if self.guild and question["user_id"] else None
        return {
            "id": str(question["id"]), "text": question["text"], "category": question["category"],
            "answers": question["answers"], "origin": question["origin"], "status": question["status"],
            "asked": question["asked"], "times": question["times"], "first": question["front"] < 0,
            "from": member.display_name if member else None,
        }

    async def questions(self, which, category, search, skip: int) -> dict:
        if which not in FILTERS:
            raise QotdError("There is no such list.")
        found = await self.store.page(which, text(category, "The category", MAX_CATEGORY),
                                      text(search, "The search", MAX_SEARCH), await self._order(), skip, PAGE + 1)
        return {"questions": [self.describe(one) for one in found[:PAGE]], "more": len(found) > PAGE}
