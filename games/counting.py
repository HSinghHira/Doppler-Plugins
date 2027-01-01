"""Counting: members count up together in a channel, one number each.

Every so many numbers, those who counted the most since the last time stand on a podium. Messages are not stored, and
times are kept as the ID of the message they belong to, because Discord's IDs hold the time.
"""

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass, replace

import aiohttp
import discord

from . import png, scenes
from .canvas import GOLD, WHITE, file
from .errors import GameError
from .guard import operation
from .money import plain
from .rules.numbers import read
from .screen import BLUE, GREY, NOBODY, Button, Form, Screen, reply

MAX_NEXT = 1_000_000_000
GRACE = 5_000               # Milliseconds. Two members often write at once, and whoever is later did nothing wrong.
MAX_MISSED, CATCH_UP = 2_000, 60    # Messages and seconds.
NOTE = 10                   # Seconds until a short explanation goes away, in a channel that is kept tidy.
STEPS = {"reset": None, "hundred": 100, "ten": 10}
SHARES = (50, 30, 20)       # Percent of the coins for the podium.
MEDALS = ("🥇", "🥈", "🥉")
NEEDED = (("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("attach_files", "Attach Files"),
          ("read_message_history", "Read Message History"))


def milliseconds(message_id: int) -> int:
    """When a message was sent. Good for comparing two of them."""
    return message_id >> 22


def _some(number: int, one: str) -> str:
    return f"{number:,} {one}{'' if number == 1 else 's'}"


@dataclass(frozen=True)
class State:
    channel_id: int = 0
    count: int = 0          # The last right number.
    user_id: int = 0        # Who wrote it, or 0 when anybody may go on.
    message_id: int = 0     # Where they wrote it.
    seen_id: int = 0        # The newest message with a number, right or wrong.
    lost_id: int = 0        # The last mistake that cost something.
    used: int = 0           # Second chances used up in this run.
    record: int = 0
    record_id: int = 0
    old_record: int = 0     # The record when this run began.
    since_id: int = 0       # The first number since the last podium.


@dataclass(frozen=True)
class Counter:
    """A member. Those that start with `new_` are since the last podium."""

    user_id: int
    counted: int = 0
    mistakes: int = 0
    highest: int = 0
    mistake_id: int = 0
    last_id: int = 0        # Their last right number.
    first_places: int = 0
    podiums: int = 0
    new_counted: int = 0
    new_mistakes: int = 0


@dataclass(frozen=True)
class Mistake:
    message_id: int
    user_id: int
    wrote: int
    expected: int
    back_to: int


@dataclass
class Podium:
    number: int
    people: list[Counter]   # Everybody who took part, the best first.
    since_id: int
    until_id: int


@dataclass
class Outcome:
    """What a message meant, and how the bot answers."""

    kind: str               # counted, mistake, aside (did not count) or chat
    emoji: str | None = None
    text: str | None = None
    brief: bool = False     # The text only helps for a moment.
    podium: Podium | None = None
    lost: int = 0           # How far they got, when they have to start from 1 again.
    best: bool = False      # Whether that was a new record.


class Counting:
    def __init__(self, service):
        self.service, self.store, self.log = service, service.store, service.log
        self.state = State()
        self.failure: str | None = None     # Discord's last refusal, for the page.
        self._current = False   # Whether everything written in the channel so far was looked at.
        self._lenient = False   # Whether the next wrong number may be our fault.
        self._noted: tuple | None = None    # The last explanation, so that nobody can make the bot repeat it.
        self._guarded = 0       # The number whose loss was announced.
        self._lock = asyncio.Lock()
        self._faces: OrderedDict[str, tuple] = OrderedDict()

    async def start(self):
        self.state = await self.store.counting(State)

    async def _save(self, **changes):
        state = replace(self.state, **changes)
        await self.store.save_counting(state)
        self.state = state

    def _note_failure(self, message: str):
        """Keep a problem for the page, and log it once rather than for every message."""
        if message != self.failure:
            self.log.warning("%s", message)
        self.failure = message

    # ------------------------------------------------------------------- setup

    def _other(self):
        """The separate Counting Game plugin, if it runs."""
        loaded = self.service.bot.plugins.loaded.get("counting")
        return getattr(loaded and loaded.instance, "service", None)

    async def _channel(self, config) -> discord.TextChannel | None:
        """Where members count, or None while they cannot."""
        if "counting" in config.off or not config.counting_channel_id:
            return None
        other = self._other()
        if other and (await other.config())["channel_id"] == config.counting_channel_id:
            return None     # Two bots in one channel would only confuse everybody.
        return self.service.lobby.channel(config.counting_channel_id)

    async def _require_channel(self, config) -> discord.TextChannel:
        self.service.require_guild()
        channel = await self._channel(config)
        if channel is None:
            raise GameError((await self.problems(config) or ["Turn on Counting first."])[0])
        return channel

    async def problems(self, config) -> list[str]:
        if "counting" in config.off:
            return []
        if not config.counting_channel_id:
            return ["Choose the channel for Counting in Settings. Until then, nobody can count."]
        channel = self.service.lobby.channel(config.counting_channel_id)
        if channel is None:
            return ["The channel for Counting no longer exists or is not a text channel. Choose another one."]
        if await self._channel(config) is None:
            return [f"The separate Counting Game plugin already counts in #{channel.name}. Under Counting, take over "
                    "its numbers, then turn that plugin off."]
        needed = [*NEEDED]
        if config.counting_reactions:
            needed.append(("add_reactions", "Add Reactions"))
        if config.counting_tidy:
            needed.append(("manage_messages", "Manage Messages"))
        permissions = channel.permissions_for(channel.guild.me)
        missing = [name for key, name in needed if not getattr(permissions, key)]
        if missing:
            return [f"For Counting, the bot is missing {', '.join(missing)} in #{channel.name}."]
        return [self.failure] if self.failure else []

    async def rules(self, config) -> list[str]:
        """How to play with the current settings, in Discord's formatting."""
        lines = ["Write the next number in the channel. Together, you count up from 1."]
        lines.append({
            "ignore": "Take turns: after your number, somebody else has to go on.",
            "mistake": "Take turns: two numbers in a row by the same member are a mistake.",
            "allow": "You can write several numbers in a row.",
        }[config.counting_turns])
        if config.counting_sums:
            lines.append("Sums such as `6*7` or `(5+3)^2` work, too. A wrong sum costs nothing.")
        if config.counting_mistake == "keep":
            lines.append("Nothing is lost after a wrong number.")
        else:
            lost = {"reset": "you start again from 1", "hundred": "you go back to the last full hundred",
                    "ten": "you go back to the last full ten"}[config.counting_mistake]
            forgiven = f"{_some(config.counting_chances, 'mistake')} will be forgiven. After that, "
            lines.append(f"{forgiven if config.counting_chances else 'After a wrong number, '}{lost}.")
        if config.counting_pause:
            lines.append(f"Whoever makes a mistake pauses for {_some(config.counting_pause, 'minute')}.")
        if config.counting_every:
            line = f"Every {config.counting_every:,} numbers, the three who counted the most stand on the podium"
            if config.counting_coins:
                line += f" and share {(await self.service.currency()).text(config.counting_coins)}"
            lines.append(f"{line}.")
        return lines

    # -------------------------------------------------------------- catching up

    def interrupted(self):
        """The connection was lost, so messages may be missing."""
        self._current = False

    @operation
    async def look(self):
        """Count what was written while nobody was looking."""
        config = await self.service.config()
        channel = await self._channel(config)
        if channel is None:
            if self.state.channel_id and ("counting" in config.off or not config.counting_channel_id):
                async with self._lock:      # Turned off. Turning it on again is a new start.
                    await self._save(channel_id=0)
            return
        async with self._lock:
            new = self.state.channel_id != channel.id
            text, podium = await self._catch_up(channel, config)
        if new:
            return await self._welcome(channel, config)
        if text:
            await self._say(channel, text)
        if podium:
            await self._celebrate(channel, podium, config)

    async def _catch_up(self, channel, config, before=None) -> tuple[str | None, Podium | None]:
        """Read the numbers that were missed. Right ones count, and wrong ones cost nothing:
        without the bot's reactions, members could not know where they stood."""
        if self.state.channel_id != channel.id:
            # A new channel. What was written there earlier has nothing to do with the game.
            seen = before.id - 1 if before else channel.last_message_id or 0
            await self._save(channel_id=channel.id, message_id=0, seen_id=seen)
            self._current = True
            return None, None
        if self._current:
            return None, None
        self._current = True
        found, total, podium = 0, 0, None
        try:
            async with asyncio.timeout(CATCH_UP):
                after = discord.Object(self.state.seen_id) if self.state.seen_id else None
                async for message in channel.history(limit=MAX_MISSED, after=after, before=before, oldest_first=True):
                    total += 1
                    number = self._number(message, config)
                    if number is None:
                        continue
                    value, simple = number
                    found += simple
                    if value == self.state.count + 1 and self._may_go_on(message.author.id, config):
                        podium = await self._count(message, config) or podium
                        found += not simple
                    else:
                        await self._save(seen_id=message.id)
                        # Whoever goes on from there cannot know that it did not count.
                        self._lenient = self._lenient or simple
        except (discord.HTTPException, TimeoutError) as error:
            self._lenient = True
            self._note_failure(f"The messages in #{channel.name} could not be read ({type(error).__name__}), so "
                               "numbers written while the bot was away are missing.")
        if total >= MAX_MISSED:
            self._lenient = True
        return f"👋 I was away for a moment. The next number is {self._next}." if found else None, podium

    # ------------------------------------------------------------------ playing

    @property
    def _next(self) -> str:
        return f"**{self.state.count + 1:,}**"

    @staticmethod
    def _number(message, config) -> tuple[int, bool] | None:
        if message.author.bot or message.webhook_id:
            return None
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return None
        return read(message.content, config.counting_sums)

    def _may_go_on(self, user_id: int, config) -> bool:
        return config.counting_turns == "allow" or self.state.user_id != user_id

    @operation
    async def wrote(self, message):
        """Somebody wrote a message somewhere on the server."""
        config = await self.service.config()
        if message.channel.id != config.counting_channel_id or (channel := await self._channel(config)) is None:
            return
        async with self._lock:
            if self.state.channel_id == channel.id and message.id <= self.state.seen_id:
                return  # Catching up was faster.
            new = self.state.channel_id != channel.id
            missed, podium = await self._catch_up(channel, config, message)
            outcome = await self._judge(message, config)
        if missed:
            await self._say(channel, missed)
        await self._answer(message, outcome, config)
        if podium := outcome.podium or podium:
            await self._celebrate(channel, podium, config)
        if new:
            await self._welcome(channel, config)

    async def _count(self, message, config) -> Podium | None:
        """A right number. Returns the podium when it completes one."""
        number = self.state.count + 1
        changes = {"count": number, "user_id": message.author.id, "message_id": message.id, "seen_id": message.id,
                   "since_id": self.state.since_id or message.id}
        if number > self.state.record:
            changes |= {"record": number, "record_id": message.id}
        who = await self.store.counter(Counter, message.author.id)
        await self.store.save_counter(replace(
            who, counted=who.counted + 1, highest=max(who.highest, number), last_id=message.id,
            new_counted=who.new_counted + 1))
        await self._save(**changes)
        if not config.counting_every or number % config.counting_every:
            return None
        people = [one for one in await self.store.counters(Counter) if one.new_counted]
        # As many numbers: fewer mistakes are better, and then whoever got there first.
        people.sort(key=lambda one: (-one.new_counted, one.new_mistakes, one.last_id))
        podium = Podium(number, people, self.state.since_id, message.id)
        places = {one.user_id: place for place, one in enumerate(people[:3], start=1)}
        await self.store.new_podium(number, message.id, [(one.user_id, one.new_counted) for one in people[:3]],
                                    places)
        await self._save(since_id=0)
        return podium

    async def _judge(self, message, config) -> Outcome:
        number = self._number(message, config)
        if number is None:
            return Outcome("chat")
        (value, simple), state, who = number, self.state, message.author.mention
        expected = state.count + 1

        counter = await self.store.counter(Counter, message.author.id)
        rest = counter.mistake_id and config.counting_pause * 60_000 - (
            milliseconds(message.id) - milliseconds(counter.mistake_id))
        if rest and rest > 0:
            await self._save(seen_id=message.id)
            return self._aside(message, f"{who} made a mistake and pauses for another "
                                        f"{_some(-(-rest // 60_000), 'minute')}. The next number is {self._next}.")

        if value == expected:
            if self._may_go_on(message.author.id, config):
                self._lenient = False
                podium = await self._count(message, config)
                emoji = "💯" if value % 100 == 0 else "🏆" if 0 < state.old_record < value else "✅"
                return Outcome("counted", emoji, podium=podium)
            if config.counting_turns == "mistake":
                return await self._mistake(message, value, config, "wrote two numbers in a row")
            await self._save(seen_id=message.id)
            return self._aside(message, f"{who}, somebody else has to go on. The next number is still {self._next}.")

        await self._save(seen_id=message.id)
        if not simple:
            return Outcome("aside", "❓")
        if self._lenient:
            self._lenient = False
            return Outcome("aside", "❓", f"👋 I was away for a moment. The next number is {self._next}.")
        now = milliseconds(message.id)
        if value == state.count and now - milliseconds(state.message_id) < GRACE:
            return Outcome("aside", "⏱️")
        if now - milliseconds(state.lost_id) < GRACE:
            return Outcome("aside", "⏱️")  # Written before they could see that the count was lost.
        if state.count == 0:
            return Outcome("aside", "1️⃣")
        return await self._mistake(message, value, config, f"wrote {value:,}")

    def _aside(self, message, text: str) -> Outcome:
        """A number that does not count. Say why, but only once for each member and number."""
        note = (message.author.id, self.state.count)
        text, self._noted = None if note == self._noted else text, note
        return Outcome("aside", "⏳", text and f"⏳ {text}", brief=True)

    async def _mistake(self, message, value: int, config, what: str) -> Outcome:
        state = self.state
        expected = state.count + 1
        text = f"❌ {message.author.mention} {what}"
        text += "." if value == expected else f", but {expected:,} was next."
        changes, lost = {"seen_id": message.id}, 0
        if config.counting_mistake == "keep":
            text += " Nothing is lost."
        elif state.used < config.counting_chances:
            changes["used"] = state.used + 1
            left = config.counting_chances - changes["used"]
            text += f" Forgiven this time, with {_some(left, 'second chance')} left." if left else \
                " Forgiven this time, but that was the last second chance."
        else:
            step = STEPS[config.counting_mistake]
            back = state.count - state.count % step if step else 0
            lost = 0 if back else state.count
            changes |= {"count": back, "user_id": 0, "message_id": 0, "used": 0, "lost_id": message.id,
                        "old_record": state.record}
            text += f" You made it to **{state.count:,}**"
            text += ", a new record!" if state.record > state.old_record else "."
        await self._save(**changes)
        who = await self.store.counter(Counter, message.author.id)
        await self.store.save_counter(replace(
            who, mistakes=who.mistakes + 1, mistake_id=message.id, new_mistakes=who.new_mistakes + 1))
        await self.store.add_mistake(Mistake(message.id, message.author.id, value, expected, self.state.count))
        return Outcome("mistake", "❌", f"{text} The next number is {self._next}.", lost=lost,
                       best=state.record > state.old_record)

    # --------------------------------------------------------------- the podium

    async def _face(self, member) -> tuple | None:
        """Somebody's profile picture, or None when Discord does not send it."""
        try:
            asset = member.display_avatar.replace(size=128, format="png")
            if asset.url not in self._faces:
                data = await asyncio.wait_for(asset.read(), 5)
                self._faces[asset.url] = await asyncio.to_thread(png.decode, data)
                while len(self._faces) > 30:
                    self._faces.popitem(last=False)
            return self._faces[asset.url]
        except (discord.DiscordException, aiohttp.ClientError, TimeoutError, png.ImageError, AttributeError) as error:
            self.log.info("A profile picture could not be used (%s).", type(error).__name__)
            return None

    async def _reward(self, podium: Podium, config) -> dict[int, int]:
        """Coins for the podium. Somebody who counts alone gets none, or they could make as many as they like."""
        paid, guild = {}, self.service.guild
        for place, one in enumerate(podium.people[:3]):
            member = guild and guild.get_member(one.user_id)
            detail = f"Place {place + 1} at {podium.number:,}, with {_some(one.new_counted, 'number')}"
            amount = config.counting_coins * SHARES[place] // 100 if len(podium.people) > 1 else 0
            if member and amount and (got := await self.service.bank.reward(
                    member, "counting", amount, config.trivia_day, detail)):
                paid[one.user_id] = got
            else:
                await self.store.add(one.user_id, "counting", "won", detail)
        for place, one in enumerate(podium.people):
            await self.store.count(one.user_id, "counting", won=place < 3)
        return paid

    async def _celebrate(self, channel, podium: Podium, config):
        """The picture with the best three since the last one."""
        paid, currency = await self._reward(podium, config), await self.service.currency()
        members = [channel.guild.get_member(one.user_id) for one in podium.people[:3]]
        names = [member.display_name if member else "Former member" for member in members]
        faces = await asyncio.gather(*(self._face(member) for member in members))
        total = sum(one.new_counted for one in podium.people)
        slips = sum(one.new_mistakes for one in podium.people)
        seconds = (milliseconds(podium.until_id) - milliseconds(podium.since_id)) // 1000 if podium.since_id else 0
        facts = [_some(total, "number"), _some(len(podium.people), "member"), _some(slips, "mistake")]
        if seconds >= 60:
            facts.append(scenes.duration(seconds))
        best = [(name, one.new_counted, one.new_mistakes, face)
                for name, one, face in zip(names, podium.people, faces, strict=False)]
        picture = await asyncio.to_thread(scenes.podium, podium.number, best, " · ".join(facts))
        lines = [f"🎉 **{podium.number:,}!** These are the best counters since the last podium:"]
        for medal, member, name, one in zip(MEDALS, members, names, podium.people, strict=False):
            line = f"{medal} {member.mention if member else plain(name)} · {_some(one.new_counted, 'right number')}"
            if coins := paid.get(one.user_id):
                line += f" · +{currency.text(coins)}"
            lines.append(line)
        lines.append(f"\nWho writes {self._next}?")
        await self._post(channel, "\n".join(lines), picture, f"The podium at {podium.number:,}: " + ", ".join(names),
                         "post the podium")

    # ------------------------------------------------------------------ banners

    async def _post(self, channel, text: str, picture: bytes, alt: str, what: str) -> bool:
        """A picture for everybody, with buttons that answer privately."""
        view, shown = Screen("counting", text, picture, self._buttons("see-"), alt=alt).view(
            "counting", self.service.logos.ready)
        return await self._try(channel.send(view=view, file=shown, allowed_mentions=NOBODY), what, channel)

    async def _introduce(self, channel, config, title: str, what: str) -> bool:
        text = "\n".join([title, *(f"- {line}" for line in await self.rules(config)),
                          f"\nThe next number is {self._next}."])
        picture = await asyncio.to_thread(file, "covers/counting")
        return await self._post(channel, text, picture, "Counting: write the next number", what)

    async def _welcome(self, channel, config):
        """Counting is new in this channel, or was turned on again."""
        if config.counting_banners:
            title = "**Counting goes on here!**" if self.state.count else "**Counting starts here!**"
            await self._introduce(channel, config, title, "post the banner")

    async def _start_over(self, channel, text: str, reached: int, best: bool) -> bool:
        """The count was lost, so everybody starts from 1 again."""
        picture = await asyncio.to_thread(scenes.start_over, reached, self.state.record, best)
        return await self._post(channel, text, picture, f"The count starts again from 1, after {reached:,}",
                                "post the banner")

    # ---------------------------------------------------------------- answering

    async def _answer(self, message, outcome: Outcome, config):
        staff = message.author.guild_permissions.manage_messages
        remove = config.counting_tidy and outcome.kind in ("chat", "aside") and not staff
        if outcome.lost and config.counting_banners:
            await self._start_over(message.channel, outcome.text, outcome.lost, outcome.best)
        elif outcome.text:
            await self._say(message.channel, outcome.text, NOTE if remove and outcome.brief else None)
        if remove:
            await self._try(message.delete(), "delete a message", message.channel)
        elif outcome.emoji and config.counting_reactions:
            await self._try(message.add_reaction(outcome.emoji), "react to a number", message.channel)

    async def _try(self, action, what: str, channel) -> bool:
        try:
            await action
        except discord.NotFound:
            return False    # The message is gone already.
        except discord.Forbidden:
            self._note_failure(f"Discord did not let the bot {what} in #{channel.name}. Check its permissions there.")
            return False
        except (discord.HTTPException, OSError) as error:
            self._note_failure(f"The bot could not {what} in #{channel.name} ({type(error).__name__}).")
            return False
        self.failure = None
        return True

    async def _say(self, channel, text: str, seconds: float | None = None) -> bool:
        return await self._try(channel.send(text, allowed_mentions=NOBODY, delete_after=seconds), "write", channel)

    @operation
    async def lost(self, message_ids, content: str | None = None):
        """Messages were deleted, or one was edited to say `content`."""
        state = self.state
        if not state.message_id or state.message_id not in message_ids or self._guarded == state.message_id:
            return
        config = await self.service.config()
        channel = await self._channel(config)
        if not config.counting_guard or channel is None or channel.id != state.channel_id:
            return
        if content is not None and (number := read(content, config.counting_sums)) and number[0] == state.count:
            return
        # Somebody may have gone on while the settings were read.
        if self.state.message_id != state.message_id or self._guarded == state.message_id:
            return
        self._guarded = state.message_id
        what = "was deleted" if content is None else "was edited"
        await self._say(channel, f"👀 The message by <@{state.user_id}> with the number **{state.count:,}** {what}. "
                                 f"The next number is {self._next}.")

    # ------------------------------------------------------------------ messages

    def _buttons(self, prefix: str, staff: bool = False) -> list:
        """With `see-`, they answer with a new private message. Without, they change the one they are on."""
        rows = [[Button(f"{prefix}top", "Best counters", BLUE, "🏆"), Button(f"{prefix}mine", "My numbers", GREY, "📊"),
                 Button(f"{prefix}now", "Next number and rules", GREY, "🔢")]]
        if staff:
            rows.append([Button("next", "Change the next number", GREY, "✏️"),
                         Button("rules", "Post the rules in the channel", GREY, "📌")])
        return rows

    async def screen(self, member, what: str = "now") -> Screen:
        config, state, staff = await self.service.config(), self.state, member.guild_permissions.manage_guild
        channel, text, below = await self._channel(config), "", ""
        if what == "top":
            lines = []
            for entry in (await self._ranked())[:10]:
                sign = MEDALS[entry["rank"] - 1] if entry["rank"] < 4 else f"**#{entry['rank']}**"
                wins = f" · {_some(entry['first_places'], 'podium win')}" if entry["first_places"] else ""
                lines.append(f"{sign} {plain(entry['name'])} · **{entry['counted']:,}** right, "
                             f"{entry['mistakes']:,} wrong{wins}")
            text = "**The best counters of all time**\n" + ("\n".join(lines) or "Nobody has counted yet.")
        elif what == "mine":
            mine = next((entry for entry in await self._ranked() if entry["id"] == str(member.id)), None)
            if mine is None:
                text = "You have not counted yet."
            else:
                share = 100 * mine["counted"] // ((mine["counted"] + mine["mistakes"]) or 1)
                text = f"You are **#{mine['rank']}** with **{mine['counted']:,}** right and {mine['mistakes']:,} " \
                       f"wrong, so {share}% were right.\nHighest number: {mine['highest']:,}\nOn the podium: " \
                       f"{_some(mine['podiums'], 'time')}, {mine['first_places']:,} as number one\n" \
                       f"Since the last podium: {_some(mine['new'], 'right number')}"
        else:
            lines = [f"Count in {channel.mention}. The next number is {self._next}." if channel else
                     "Nobody can count right now.", "", *(f"- {line}" for line in await self.rules(config))]
            if staff:
                lines += [f"⚠️ {problem}" for problem in await self.problems(config)]
            text = "\n".join(lines)
            if config.counting_every:
                left = config.counting_every - state.count % config.counting_every
                below = f"{_some(left, 'number')} to the next podium"
        every = config.counting_every
        facts = [("Record", f"{state.record:,}", GOLD),
                 ("Next podium", f"{state.count - state.count % every + every:,}" if every else "Off", WHITE)]
        picture = await asyncio.to_thread(scenes.counting, state.count + 1, facts,
                                          state.count % every / every if every else 0)
        return Screen("counting", text, picture, self._buttons("", staff and channel is not None), below,
                      alt=f"The next number is {state.count + 1:,}, the record {state.record:,}")

    async def show(self, interaction, what: str = "now", fresh: bool = True):
        view, picture = (await self.screen(interaction.user, what)).view("counting", self.service.logos.ready)
        if fresh:
            await interaction.response.send_message(view=view, file=picture, ephemeral=True, allowed_mentions=NOBODY)
        else:
            await interaction.response.edit_message(view=view, attachments=[picture], allowed_mentions=NOBODY)

    async def press(self, interaction, action: str):
        what = action.removeprefix("see-")
        if what in ("top", "mine", "now"):
            return await self.show(interaction, what, fresh=what != action)
        if not interaction.user.guild_permissions.manage_guild:
            raise GameError("You need the Manage Server permission to do that.")
        if action == "rules":
            return await reply(interaction, f"✅ Posted in #{await self.post_rules()}.")
        if action != "next":
            raise GameError("That is no longer possible.")

        async def typed(answer, text):
            number = text.strip().replace(",", "")
            await self.set_next(int(number) if number.isascii() and number.isdigit() and len(number) < 12 else None)
            await self.show(answer, fresh=False)

        return await interaction.response.send_modal(Form(
            self.service, "Counting", "The number that has to come next", typed, value=str(self.state.count + 1),
            most=15))

    # --------------------------------------------------------------------- staff

    @operation
    async def set_next(self, number) -> bool:
        """Go on from another number, for example to undo a mistake. Returns whether the channel was told."""
        if type(number) is not int or not 1 <= number <= MAX_NEXT:
            raise GameError(f"The next number must be between 1 and {MAX_NEXT:,}.")
        config = await self.service.config()
        channel, reached = await self._require_channel(config), self.state.count
        async with self._lock:
            await self._save(
                channel_id=channel.id, count=number - 1, user_id=0, message_id=0, used=0, lost_id=0,
                seen_id=max(self.state.seen_id, channel.last_message_id or 0), old_record=self.state.record)
            self._current, self._lenient = True, False
        if number == 1 and reached and config.counting_banners:
            return await self._start_over(channel, f"🔄 The count starts again. The next number is {self._next}.",
                                          reached, False)
        return await self._say(channel, f"✏️ The next number is now {self._next}.")

    @operation
    async def post_rules(self) -> str:
        """Explain the game in its channel. Returns the channel's name."""
        config = await self.service.config()
        channel = await self._require_channel(config)
        if not await self._introduce(channel, config, "**How to count**", "post the rules"):
            raise GameError(self.failure or "The rules could not be posted. Try again.", 502)
        return channel.name

    @operation
    async def take_over(self) -> dict:
        """Continue where the separate Counting Game plugin is. That one stays as it is."""
        other = self._other()
        if other is None:
            raise GameError("The separate Counting Game plugin is not running.")
        theirs, people, config = other.state, await other.store.players(), await other.config()
        if not config["channel_id"]:
            raise GameError("The separate Counting Game plugin has no channel yet, so there is nothing to take over.")
        async with self._lock:
            await self.store.replace_counters([
                Counter(one.user_id, one.counted, one.mistakes, one.highest, one.mistake_id) for one in people])
            await self._save(
                channel_id=config["channel_id"], count=theirs.count,
                user_id=theirs.user_id, message_id=theirs.message_id,
                seen_id=theirs.seen_id, lost_id=0, used=theirs.used, record=theirs.record, record_id=theirs.record_id,
                old_record=theirs.old_record, since_id=0)
            self._current = self._lenient = False
        for key in ("channel_id", "mistake", "chances", "turns", "pause", "sums", "reactions", "guard", "tidy"):
            await self.service.settings.set(f"counting_{key}", config[key])
        await self.service.settings.set("on_counting", True)
        await self.service.lobby.refresh()
        return {"next": theirs.count + 1, "members": len(people)}

    @operation
    async def forget(self):
        """Delete the statistics, the mistakes and the record. The count stays."""
        async with self._lock:
            await self.store.forget_counters(None)
            await self._save(record=self.state.count, record_id=self.state.message_id, old_record=0, since_id=0)

    # ------------------------------------------------------------------- looking

    async def _ranked(self) -> list[dict]:
        """Everybody who is still here, the best first."""
        guild, found = self.service.guild, []
        for one in await self.store.counters(Counter):
            member = guild and guild.get_member(one.user_id)
            if member and (one.counted or one.mistakes):
                found.append({
                    "rank": len(found) + 1, "id": str(one.user_id), "name": member.display_name, "counted": one.counted,
                    "mistakes": one.mistakes, "highest": one.highest, "first_places": one.first_places,
                    "podiums": one.podiums, "new": one.new_counted})
        return found

    @operation
    async def overview(self) -> dict:
        config, state = await self.service.config(), self.state
        channel, people = await self._channel(config), await self._ranked()
        last = await self.store.last_podium()
        name = self.service.describe

        def sent(message_id):
            return milliseconds(message_id) // 1000 + discord.utils.DISCORD_EPOCH // 1000 if message_id else 0

        return {
            "connected": self.service.guild is not None,
            "on": "counting" not in config.off,
            "channel": channel.name if channel else None,
            "problems": await self.problems(config),
            "next": state.count + 1, "most_next": MAX_NEXT,
            "last": name(state.user_id)["name"] if state.user_id else None,
            "record": state.record, "record_at": sent(state.record_id),
            "chances": None if config.counting_mistake == "keep" or not config.counting_chances else
            {"left": max(0, config.counting_chances - state.used), "total": config.counting_chances},
            "every": config.counting_every,
            "rules": await self.rules(config),
            "counted": sum(entry["counted"] for entry in people), "members": len(people), "best": people[:25],
            "podium": last and {"number": last["number"], "at": sent(last["message_id"]), "places": [
                {"name": name(user)["name"], "counted": counted} for user, counted in last["places"]]},
            "mistakes": [{
                "id": str(entry.message_id), "name": name(entry.user_id)["name"], "wrote": entry.wrote,
                "expected": entry.expected, "next": entry.back_to + 1, "at": sent(entry.message_id),
                # Only the last loss can be undone, and only while it still makes a difference.
                "undo": entry.message_id == state.lost_id and state.count + 1 < entry.expected <= MAX_NEXT,
            } for entry in (await self.store.mistakes(Mistake))[:10]],
            "other": self._other() is not None,
            "now": int(time.time()),
        }
