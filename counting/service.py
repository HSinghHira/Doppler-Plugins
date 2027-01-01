"""The game. Events, commands and the dashboard all end up here."""

import asyncio
import functools
from dataclasses import dataclass, replace

import discord

from .errors import CountingError
from .numbers import read
from .store import Mistake, State, Store

MAX_NEXT = 1_000_000_000
# Two members often write the same number at once. Whoever is later did nothing wrong.
GRACE_MS = 5_000
MAX_MISSED = 2_000
CATCH_UP_SECONDS = 60
NOTE_SECONDS = 10
STEPS = {"reset": None, "hundred": 100, "ten": 10}
SHOWN_PLAYERS, SHOWN_MISTAKES = 100, 10

NEEDED = (
    ("view_channel", "View Channel"), ("send_messages", "Send Messages"),
    ("read_message_history", "Read Message History"),
)


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise CountingError("Counting is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


def milliseconds(message_id: int) -> int:
    """When a message was sent. Good for comparing two of them."""
    return message_id >> 22


def sent_at(message_id: int) -> str | None:
    return discord.utils.snowflake_time(message_id).isoformat() if message_id else None


def _plural(number: int, one: str) -> str:
    return f"{number:,} {one}" if number == 1 else f"{number:,} {one}s"


@dataclass
class Outcome:
    """What a message meant, and how the bot answers."""

    kind: str               # counted, mistake, aside (did not count) or chat
    emoji: str | None = None
    text: str | None = None
    brief: bool = False     # The text only helps for a moment.


class CountingService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.store = Store(plugin.ctx.db)
        self.state = State()
        self.stopping = False
        self.failure: str | None = None  # Discord's last refusal, for the page.
        self._current = False   # Whether everything written in the channel so far was looked at.
        self._lenient = False   # Whether the next wrong number may be our fault.
        self._noted: tuple | None = None    # The last explanation, so that nobody can make the bot repeat it.
        self._guarded = 0       # The number whose loss was announced.
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()

    async def start(self):
        await self.store.migrate()
        self.state = await self.store.state()

    def begin(self):
        self._task = asyncio.create_task(self._first_look())

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a number was still being handled.")

    async def _first_look(self):
        # setup() runs before the login on a normal start, so wait here and not there.
        await self.bot.wait_until_ready()
        try:
            await self.look()
        except CountingError:
            pass  # The plugin is stopping.
        except Exception:
            self.log.exception("Could not look for numbers written while the bot was away.")

    async def _save(self, **changes):
        state = replace(self.state, **changes)
        await self.store.save_state(state)
        self.state = state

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
            raise CountingError("The bot is not connected to Discord yet. Try again in a moment.", 503)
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
        return config

    @staticmethod
    def _channel(guild, config: dict) -> discord.TextChannel | None:
        channel = guild.get_channel(config["channel_id"]) if guild and config["channel_id"] else None
        return channel if isinstance(channel, discord.TextChannel) else None

    def _require_channel(self, config: dict) -> discord.TextChannel:
        channel = self._channel(self._require_guild(), config)
        if channel is None:
            raise CountingError("Choose the counting channel in the plugin's settings first.")
        return channel

    def problems(self, guild, config: dict) -> list[str]:
        if not config["channel_id"]:
            return ["Choose the counting channel in the settings. Until then, nobody can play."]
        channel = self._channel(guild, config)
        if channel is None:
            return ["The counting channel no longer exists or is not a normal text channel. Choose another one."]
        permissions = channel.permissions_for(guild.me)
        needed = [*NEEDED]
        if config["reactions"]:
            needed.append(("add_reactions", "Add Reactions"))
        if config["tidy"]:
            needed.append(("manage_messages", "Manage Messages"))
        missing = [name for key, name in needed if not getattr(permissions, key)]
        if missing:
            return [f"The bot is missing {', '.join(missing)} in #{channel.name}."]
        return [self.failure] if self.failure else []

    def rules(self, config: dict) -> list[str]:
        """How to play with the current settings, in Discord's formatting."""
        lines = ["Write the next number in the channel. Together, you count up from 1."]
        lines.append({
            "ignore": "Take turns: after your number, somebody else has to go on.",
            "mistake": "Take turns: two numbers in a row by the same member are a mistake.",
            "allow": "You can write several numbers in a row.",
        }[config["turns"]])
        if config["sums"]:
            lines.append("Sums such as `6*7` or `(5+3)^2` work, too. A wrong sum costs nothing.")
        if config["mistake"] == "keep":
            lines.append("Nothing is lost after a wrong number.")
        else:
            lost = {"reset": "you start again from 1", "hundred": "you go back to the last full hundred",
                    "ten": "you go back to the last full ten"}[config["mistake"]]
            forgiven = f"{_plural(config['chances'], 'mistake')} will be forgiven. After that, "
            lines.append(f"{forgiven if config['chances'] else 'After a wrong number, '}{lost}.")
        if config["pause"]:
            lines.append(f"Whoever makes a mistake pauses for {_plural(config['pause'], 'minute')}.")
        return lines

    # --------------------------------------------------------------- catching up

    def interrupted(self):
        """The connection was lost, so messages may be missing."""
        self._current = False

    @operation
    async def look(self):
        """Count what was written while nobody was looking."""
        config = await self.config()
        channel = self._channel(self.guild, config)
        if channel is None:
            return
        async with self._lock:
            text = await self._catch_up(channel, config)
        if text:
            await self._say(channel, text)

    async def _catch_up(self, channel, config: dict, before=None) -> str | None:
        """Read the numbers that were missed. Right ones count, and wrong ones cost nothing:
        without the bot's reactions, members could not know where they stood."""
        if self.state.channel_id != channel.id:
            # A new channel. What was written there earlier has nothing to do with the game.
            seen = before.id - 1 if before else channel.last_message_id or 0
            await self._save(channel_id=channel.id, message_id=0, seen_id=seen)
            self._current = True
            return None
        if self._current:
            return None
        self._current = True
        found = total = 0
        try:
            async with asyncio.timeout(CATCH_UP_SECONDS):
                after = discord.Object(self.state.seen_id) if self.state.seen_id else None
                async for message in channel.history(limit=MAX_MISSED, after=after, before=before, oldest_first=True):
                    total += 1
                    number = self._number(message, config)
                    if number is None:
                        continue
                    value, plain = number
                    found += plain
                    if value == self.state.count + 1 and self._may_go_on(message.author.id, config):
                        await self._count(message)
                        found += not plain
                    else:
                        await self._save(seen_id=message.id)
                        # Whoever goes on from there cannot know that it did not count.
                        self._lenient = self._lenient or plain
        except (discord.HTTPException, TimeoutError) as error:
            self._lenient = True
            self._note_failure(f"The messages in #{channel.name} could not be read ({type(error).__name__}), so "
                               "numbers written while the bot was away are missing.")
        if total >= MAX_MISSED:
            self._lenient = True
        return f"👋 I was away for a moment. The next number is {self._next}." if found else None

    # ----------------------------------------------------------------- playing

    @property
    def _next(self) -> str:
        return f"**{self.state.count + 1:,}**"

    @staticmethod
    def _number(message, config: dict) -> tuple[int, bool] | None:
        if message.author.bot or message.webhook_id:
            return None
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return None
        return read(message.content, config["sums"])

    def _may_go_on(self, user_id: int, config: dict) -> bool:
        return config["turns"] == "allow" or self.state.user_id != user_id

    @operation
    async def wrote(self, message):
        """Somebody wrote a message somewhere on the server."""
        config = await self.config()
        channel = message.channel
        if channel.id != config["channel_id"] or not isinstance(channel, discord.TextChannel):
            return
        missed = None
        async with self._lock:
            if self.state.channel_id == channel.id and message.id <= self.state.seen_id:
                return  # Catching up was faster.
            missed = await self._catch_up(channel, config, message)
            outcome = await self._judge(message, config)
        if missed:
            await self._say(channel, missed)
        await self._answer(message, outcome, config)

    async def _count(self, message):
        number = self.state.count + 1
        changes = {"count": number, "user_id": message.author.id, "message_id": message.id, "seen_id": message.id}
        if number > self.state.record:
            changes |= {"record": number, "record_id": message.id}
        await self._save(**changes)
        player = await self.store.player(message.author.id)
        await self.store.save_player(
            replace(player, counted=player.counted + 1, highest=max(player.highest, number))
        )

    async def _judge(self, message, config: dict) -> Outcome:
        number = self._number(message, config)
        if number is None:
            return Outcome("chat")
        (value, plain), state, who = number, self.state, message.author.mention
        expected = state.count + 1

        player = await self.store.player(message.author.id)
        rest = player.mistake_id and config["pause"] * 60_000 - (
            milliseconds(message.id) - milliseconds(player.mistake_id))
        if rest and rest > 0:
            await self._save(seen_id=message.id)
            return self._aside(message, f"{who} made a mistake and pauses for another "
                                        f"{_plural(-(-rest // 60_000), 'minute')}. The next number is {self._next}.")

        if value == expected:
            if self._may_go_on(message.author.id, config):
                self._lenient = False
                await self._count(message)
                return self._counted(config)
            if config["turns"] == "mistake":
                return await self._mistake(message, value, config, "wrote two numbers in a row")
            await self._save(seen_id=message.id)
            return self._aside(message, f"{who}, somebody else has to go on. The next number is still {self._next}.")

        await self._save(seen_id=message.id)
        if not plain:
            return Outcome("aside", "❓")
        if self._lenient:
            self._lenient = False
            return Outcome("aside", "❓", f"👋 I was away for a moment. The next number is {self._next}.")
        now = milliseconds(message.id)
        if value == state.count and now - milliseconds(state.message_id) < GRACE_MS:
            return Outcome("aside", "⏱️")
        if now - milliseconds(state.lost_id) < GRACE_MS:
            return Outcome("aside", "⏱️")  # Written before they could see that the count was lost.
        if state.count == 0:
            return Outcome("aside", "1️⃣")
        return await self._mistake(message, value, config, f"wrote {value:,}")

    def _aside(self, message, text: str) -> Outcome:
        """A number that does not count. Say why, but only once for each member and number."""
        note = (message.author.id, self.state.count)
        text, self._noted = None if note == self._noted else text, note
        return Outcome("aside", "⏳", text and f"⏳ {text}", brief=True)

    def _counted(self, config: dict) -> Outcome:
        state, emoji, text = self.state, "✅", None
        if state.count % 100 == 0:
            emoji = "💯"
        elif 0 < state.old_record < state.count:
            emoji = "🏆"
        if config["milestone"] and state.count % config["milestone"] == 0:
            text = f"🎉 **{state.count:,}!** Well done, everyone. Who writes {self._next}?"
        return Outcome("counted", emoji, text)

    async def _mistake(self, message, value: int, config: dict, what: str) -> Outcome:
        state = self.state
        expected = state.count + 1
        text = f"❌ {message.author.mention} {what}"
        text += "." if value == expected else f", but {expected:,} was next."
        changes = {"seen_id": message.id}
        if config["mistake"] == "keep":
            text += " Nothing is lost."
        elif state.used < config["chances"]:
            changes["used"] = state.used + 1
            left = config["chances"] - changes["used"]
            text += f" Forgiven this time, with {_plural(left, 'second chance')} left." if left else \
                " Forgiven this time, but that was the last second chance."
        else:
            step = STEPS[config["mistake"]]
            back = state.count - state.count % step if step else 0
            changes |= {"count": back, "user_id": 0, "message_id": 0, "used": 0, "lost_id": message.id,
                        "old_record": state.record}
            text += f" You made it to **{state.count:,}**"
            text += ", a new record!" if state.record > state.old_record else "."
        await self._save(**changes)
        player = await self.store.player(message.author.id)
        await self.store.save_player(replace(player, mistakes=player.mistakes + 1, mistake_id=message.id))
        await self.store.add_mistake(Mistake(message.id, message.author.id, value, expected, self.state.count))
        return Outcome("mistake", "❌", f"{text} The next number is {self._next}.")

    # --------------------------------------------------------------- answering

    async def _answer(self, message, outcome: Outcome, config: dict):
        staff = message.author.guild_permissions.manage_messages
        remove = config["tidy"] and outcome.kind in ("chat", "aside") and not staff
        if outcome.text:
            await self._say(message.channel, outcome.text, NOTE_SECONDS if remove and outcome.brief else None)
        if remove:
            await self._try(message.delete(), "delete a message", message.channel)
        elif outcome.emoji and config["reactions"]:
            await self._try(message.add_reaction(outcome.emoji), "react to a number", message.channel)

    async def _try(self, action, what: str, channel) -> bool:
        try:
            await action
        except discord.NotFound:
            return False  # The message is gone already.
        except discord.Forbidden:
            self._note_failure(f"Discord did not let the bot {what} in #{channel.name}. Check its permissions there.")
            return False
        except discord.HTTPException as error:
            self._note_failure(f"Discord did not let the bot {what} in #{channel.name} (error {error.status}, "
                               f"code {error.code}).")
            return False
        self.failure = None
        return True

    async def _say(self, channel, text: str, seconds: float | None = None) -> bool:
        return await self._try(
            channel.send(text, allowed_mentions=discord.AllowedMentions.none(), delete_after=seconds),
            "write", channel,
        )

    @operation
    async def lost(self, message_ids, content: str | None = None):
        """Messages were deleted, or one was edited to say `content`."""
        state = self.state
        if not state.message_id or state.message_id not in message_ids or self._guarded == state.message_id:
            return
        config = await self.config()
        channel = self._channel(self.guild, config)
        if not config["guard"] or channel is None or channel.id != state.channel_id:
            return
        if content is not None and (number := read(content, config["sums"])) and number[0] == state.count:
            return
        # Somebody may have gone on while the settings were read.
        if self.state.message_id != state.message_id or self._guarded == state.message_id:
            return
        self._guarded = state.message_id
        what = "was deleted" if content is None else "was edited"
        await self._say(channel, f"👀 The message by <@{state.user_id}> with the number **{state.count:,}** {what}. "
                                 f"The next number is {self._next}.")

    # ------------------------------------------------------------------- staff

    @operation
    async def set_next(self, number) -> dict:
        """Go on from another number, for example to undo a mistake."""
        if type(number) is not int or not 1 <= number <= MAX_NEXT:
            raise CountingError(f"The next number must be between 1 and {MAX_NEXT:,}.")
        channel = self._require_channel(await self.config())
        async with self._lock:
            await self._save(
                channel_id=channel.id, count=number - 1, user_id=0, message_id=0, used=0, lost_id=0,
                seen_id=max(self.state.seen_id, channel.last_message_id or 0), old_record=self.state.record,
            )
            self._current, self._lenient = True, False
        return {"next": number, "told": await self._say(channel, f"✏️ The next number is now {self._next}.")}

    @operation
    async def post_rules(self) -> str:
        """Explain the game in its channel. Returns the channel's name."""
        config = await self.config()
        channel = self._require_channel(config)
        embed = discord.Embed(
            title="🔢 Counting", color=0x4F46E5,
            description="\n".join(f"- {line}" for line in self.rules(config)),
        )
        embed.add_field(name="Next number", value=f"{self.state.count + 1:,}")
        embed.add_field(name="Record", value=f"{self.state.record:,}")
        if not await self._try(channel.send(embed=embed), "post the rules", channel):
            raise CountingError(self.failure or "The rules could not be posted. Try again.", 502)
        return channel.name

    @operation
    async def forget(self):
        """Delete the leaderboard, the mistakes and the record. The count stays."""
        async with self._lock:
            await self.store.forget_members()
            await self._save(record=self.state.count, record_id=self.state.message_id, old_record=0)

    # ----------------------------------------------------------------- looking

    async def _ranked(self, guild) -> list[tuple[int, object, object]]:
        """Rank, member and numbers of everybody who is still here."""
        known = [(guild.get_member(player.user_id), player) for player in await self.store.players()]
        present = ((member, player) for member, player in known if member is not None)
        return [(rank, member, player) for rank, (member, player) in enumerate(present, start=1)]

    @operation
    async def leaderboard(self, limit: int = 10) -> list[dict]:
        people = await self._ranked(self._require_guild())
        return [self._describe(*entry) for entry in people if entry[2].counted][:limit]

    @operation
    async def standing(self, member) -> dict:
        for entry in await self._ranked(member.guild):
            if entry[1].id == member.id:
                return self._describe(*entry)
        raise CountingError(f"{discord.utils.escape_markdown(member.display_name)} has not counted yet.")

    @staticmethod
    def _describe(rank, member, player) -> dict:
        return {"rank": rank, "name": member.display_name, "counted": player.counted, "mistakes": player.mistakes,
                "highest": player.highest}

    @operation
    async def overview(self) -> dict:
        guild = self.guild
        if guild is None:
            return {"connected": False}
        config, state = await self.config(), self.state
        channel, mistakes = self._channel(guild, config), await self.store.mistakes()
        last = guild.get_member(state.user_id) if state.user_id else None
        people = await self._ranked(guild)

        def name(user_id):
            member = guild.get_member(user_id)
            return member.display_name if member else "Former member"

        return {
            "connected": True,
            "channel": channel.name if channel else None,
            "problems": self.problems(guild, config),
            "next": state.count + 1,
            "last": last.display_name if last else None,
            "turns": config["turns"] != "allow",
            "record": state.record,
            "record_at": sent_at(state.record_id),
            "chances": None if config["mistake"] == "keep" or not config["chances"] else
            {"left": max(0, config["chances"] - state.used), "total": config["chances"]},
            "rules": self.rules(config),
            "counted": sum(player.counted for _, _, player in people),
            "players": [self._describe(*entry) for entry in people[:SHOWN_PLAYERS]],
            "total_players": len(people),
            "mistakes": [
                {"id": str(entry.message_id), "name": name(entry.user_id), "wrote": entry.wrote,
                 "expected": entry.expected, "next": entry.back_to + 1, "at": sent_at(entry.message_id),
                 # Only the last loss can be undone, and only while it still makes a difference.
                 "undo": entry.message_id == state.lost_id and state.count + 1 < entry.expected <= MAX_NEXT}
                for entry in mistakes[:SHOWN_MISTAKES]
            ],
            "limits": {"next": MAX_NEXT},
        }
