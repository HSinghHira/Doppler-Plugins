"""Deciding about each new message, adding the reactions, and taking them away again.

Every channel with something to do has a task of its own, because Discord only
allows a few reactions a second in each. What waits for too long is left out.
"""

import asyncio
import contextlib
import functools
import json
import random
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass

import discord

from . import rules
from .emojis import emoji_key
from .errors import ReactError
from .store import Store

MAX_RULES = 50
MAX_WAITING = 15            # Messages in one channel that wait for their reactions.
MAX_PAUSE = 30 * 24         # Hours.
LOOK = 300
RETRY, MAX_TRIES = 300, 12
MAX_COOLING = 5000
PLACES = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel)
NEEDED = (("view_channel", "View Channel"), ("read_message_history", "Read Message History"),
          ("add_reactions", "Add Reactions"))
_LINK = re.compile(r"https://(?:\w+\.)?discord(?:app)?\.com/channels/(\d{15,19})/(\d{15,19})/(\d{15,19})/?")
# Discord's codes for refusals that are nobody's fault.
UNKNOWN_EMOJI, TOO_MANY, BLOCKED = 10014, 30010, 90001


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise ReactError("Auto React is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


@dataclass(frozen=True)
class Job:
    message: object
    emojis: dict[str, int]          # Each with the minutes until it goes away, or 0.
    rule_ids: tuple[str, ...]


class ReactService:
    def __init__(self, plugin):
        self.bot, self.log, self.settings = plugin.bot, plugin.log, plugin.settings
        self.store = Store(plugin.ctx.db)
        self.stopping = False
        self.trouble: dict[int | str, str] = {}     # For a channel or an emoji: what Discord refused last.
        self._read: tuple[str, list[dict]] = ("", [])
        self._editing = asyncio.Lock()
        self._cooling: dict[tuple[str, int], float] = {}    # A rule and channel, and when it may react again.
        self._waiting: dict[int, deque[Job]] = {}
        self._workers: dict[int, asyncio.Task] = {}
        self._tidier: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()

    def begin(self):
        self._tidier = asyncio.create_task(self._tidy(), name="autoreact-tidy")

    async def stop(self, patience: float = 5.0):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        self._waiting.clear()
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while reactions were still being added.")
        tasks = [task for task in (self._tidier, *self._workers.values()) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise ReactError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    @property
    def _server_emojis(self):
        return self.guild.emojis if self.guild else ()

    # ------------------------------------------------------------------ rules

    def _parse(self, text: str) -> list[dict]:
        """Read again only when it changed, because this happens for every message."""
        if text != self._read[0]:
            try:
                found = json.loads(text or "[]")
            except ValueError:
                found = []
            self._read = (text, [rule for rule in found if isinstance(rule, dict)] if isinstance(found, list) else [])
        return self._read[1]

    async def all_rules(self) -> list[dict]:
        """Not to be changed: make copies."""
        return self._parse(await self.settings.get("rules"))

    async def _save(self, changed: list[dict]):
        await self.settings.set("rules", json.dumps(changed) if changed else "")

    @staticmethod
    def _find(known: list[dict], rule_id) -> dict:
        rule = next((rule for rule in known if rule["id"] == rule_id), None)
        if rule is None:
            raise ReactError("That rule does not exist any more.", 404)
        return rule

    @operation
    async def save(self, rule_id: str | None, values) -> dict:
        """Change a rule, or add one at the end when there is no ID yet."""
        checked = rules.check(values, self._server_emojis)
        async with self._editing:
            known = await self.all_rules()
            if rule_id is None:
                if len(known) >= MAX_RULES:
                    raise ReactError(f"There can be {MAX_RULES} rules. Delete one first.")
                rule = {"id": secrets.token_hex(4), **checked}
                await self._save([*known, rule])
            else:
                old = self._find(known, rule_id)
                rule = {"id": rule_id, **checked, "origin": old.get("origin", "")}
                await self._save([rule if one is old else one for one in known])
        return rule

    @operation
    async def turn(self, rule_id, enabled) -> dict:
        if not isinstance(enabled, bool):
            raise ReactError("'enabled' must be true or false.")
        async with self._editing:
            known = await self.all_rules()
            old = self._find(known, rule_id)
            rule = {**old, "enabled": enabled}
            await self._save([rule if one is old else one for one in known])
        return rule

    @operation
    async def move(self, rule_id, by):
        if type(by) is not int or by not in (-1, 1):
            raise ReactError("'by' must be 1 or -1.")
        async with self._editing:
            known = list(await self.all_rules())
            index = known.index(self._find(known, rule_id))
            other = index + by
            if 0 <= other < len(known):
                known[index], known[other] = known[other], known[index]
                await self._save(known)

    @operation
    async def delete(self, rule_id) -> dict:
        async with self._editing:
            known = await self.all_rules()
            old = self._find(known, rule_id)
            await self._save([one for one in known if one is not old])
            await self.store.forget_rule(rule_id)
        return old

    # ---------------------------------------------------------------- pausing

    @staticmethod
    def _paused(text: str) -> dict[str, float]:
        """Channels and when they go on. 0 stands for when somebody says so."""
        try:
            found = json.loads(text or "{}")
        except ValueError:
            return {}
        now = time.time()
        return {key: until for key, until in found.items()
                if isinstance(until, (int, float)) and (not until or until > now)} if isinstance(found, dict) else {}

    @operation
    async def pause(self, channel_id: int, hours: int = 0) -> float:
        if type(hours) is not int or not 0 <= hours <= MAX_PAUSE:
            raise ReactError(f"The hours must be a whole number from 0 to {MAX_PAUSE}.")
        if not isinstance(self._require_guild().get_channel(channel_id), (*PLACES, discord.CategoryChannel)):
            raise ReactError("That channel does not exist any more.", 404)
        until = time.time() + hours * 3600 if hours else 0
        async with self._editing:
            paused = self._paused(await self.settings.get("paused"))
            await self.settings.set("paused", json.dumps({**paused, str(channel_id): until}))
        return until

    @operation
    async def resume(self, channel_id: int) -> bool:
        """Whether it was paused."""
        async with self._editing:
            paused = self._paused(await self.settings.get("paused"))
            found = paused.pop(str(channel_id), None) is not None
            await self.settings.set("paused", json.dumps(paused) if paused else "")
        return found

    # --------------------------------------------------------------- deciding

    def _is_own(self, message) -> bool:
        """Messages of this bot hold buttons and reactions with a meaning, such as those of Reaction Roles."""
        own = getattr(self.bot, "application_id", None)
        return message.author.id == self.bot.user.id or (
            own is not None and getattr(message, "application_id", None) == own)

    def _general_reason(self, message, facts: rules.Facts, config: dict) -> str | None:
        """What keeps a message from getting any reactions, whatever the rules say."""
        if self._is_own(message):
            return "It is a message of this bot, which never get reactions."
        if message.type not in rules.MESSAGE_TYPES:
            return "It is a notice by Discord, not a message somebody wrote."
        if isinstance(message.channel, discord.Thread) and message.channel.is_private():
            return "It is in a private thread."
        if not config["active"]:
            return "Auto React is turned off in the settings."
        if facts.places.intersection(self._paused(config["paused"])):
            return "Reactions are paused in this channel."
        if str(config["ignored_role_id"]) in facts.roles:
            return "The author has the role that never gets reactions."
        return None

    def _roll(self, rule: dict, channel_id: int) -> list[str]:
        """The emojis this time. None when it is too early, or by chance."""
        now, key = time.monotonic(), (rule["id"], channel_id)
        if self._cooling.get(key, 0) > now or random.random() * 100 >= rule["chance"]:  # noqa: S311
            return []
        if rule["every"]:
            if len(self._cooling) >= MAX_COOLING:
                self._cooling = {key: until for key, until in self._cooling.items() if until > now}
            self._cooling[key] = now + rule["every"]
        if not rule["pick"]:
            return rule["emojis"]
        chosen = sorted(random.sample(range(len(rule["emojis"])), rule["pick"]))
        return [rule["emojis"][index] for index in chosen]

    @operation
    async def wrote(self, message):
        """A new message."""
        if message.guild is None or self._is_own(message):
            return
        config = await self.settings.all()
        known = [rule for rule in self._parse(config["rules"]) if rule["enabled"]]
        if not known:
            return
        facts = rules.facts_of(message)
        if self._general_reason(message, facts, config):
            return
        fitting = [rule for rule in known if rules.reason_against(rule, facts) is None]
        if config["several"] == "first":
            fitting = fitting[:1]
        channel_id = message.channel.id
        waiting = self._waiting.get(channel_id)
        if not fitting or (waiting and len(waiting) >= MAX_WAITING):
            return
        rolled = [(rule, emojis) for rule in fitting if (emojis := self._roll(rule, channel_id))]
        emojis = rules.combine([(emojis, rule["remove"]) for rule, emojis in rolled])
        if emojis and not self.stopping:
            self._waiting.setdefault(channel_id, deque()).append(
                Job(message, emojis, tuple(rule["id"] for rule, _ in rolled)))
            if channel_id not in self._workers:
                self._workers[channel_id] = asyncio.create_task(self._work(channel_id), name="autoreact-channel")

    # --------------------------------------------------------------- reacting

    async def _work(self, channel_id: int):
        try:
            while not self.stopping and (waiting := self._waiting.get(channel_id)):
                try:
                    await self._react(waiting.popleft())
                except ReactError:
                    return      # The plugin is stopping.
                except Exception:
                    self.log.exception("Reactions could not be added.")
        finally:
            # Nothing in between lets go of the event loop, so no message is added unnoticed.
            self._waiting.pop(channel_id, None)
            self._workers.pop(channel_id, None)

    @operation
    async def _react(self, job: Job):
        message, now = job.message, time.time()
        dues = {emoji: now + minutes * 60 for emoji, minutes in job.emojis.items() if minutes}
        if dues:
            # Noted first, so that none stays for ever after a restart in between.
            await self.store.plan_removals(message.id, message.channel.id, dues)
        added = set()
        for emoji in job.emojis:
            if self.stopping or not await self._add(message, emoji, added):
                break
        for emoji in dues.keys() - added:
            await self.store.removed(message.id, emoji)
        if added:
            await self.store.count(job.rule_ids, now)
        if added & dues.keys():
            self._wake.set()

    async def _add(self, message, emoji: str, added: set[str]) -> bool:
        """Whether it makes sense to go on with the next emoji."""
        channel = message.channel
        try:
            await message.add_reaction(emoji)
        except discord.Forbidden as error:
            if error.code != BLOCKED:   # Otherwise, the author has blocked the bot.
                self._note(channel.id, f"Discord did not allow the bot to react in #{channel.name}. It needs View "
                                       "Channel, Read Message History and Add Reactions there.")
            return False
        except discord.HTTPException as error:
            if error.code == UNKNOWN_EMOJI:
                name = rules.title({"name": "", "emojis": [emoji]})
                self._note(emoji_key(emoji), f"Discord does not know the emoji {name}.")
                return True
            if error.code != TOO_MANY and not isinstance(error, discord.NotFound):
                # When it is not found, it was deleted in the meantime, for example by a filter.
                self.log.info("A reaction in channel %s was refused: %s", channel.id, error)
            return False
        except (OSError, TimeoutError) as error:
            self.log.info("A reaction could not be sent: %s", type(error).__name__)
            return False
        else:
            added.add(emoji)
            self.trouble.pop(channel.id, None)
            self.trouble.pop(emoji_key(emoji), None)
        return True

    def _note(self, key, text: str):
        """Keep a problem for the page, and log it once rather than for every message."""
        if self.trouble.get(key) != text:
            self.log.warning("%s", text)
        self.trouble[key] = text

    # ------------------------------------------------------ taking them away

    @operation
    async def deleted(self, message_ids):
        await self.store.forget(message_ids)

    async def _tidy(self):
        await self.bot.wait_until_ready()
        while not self.stopping:
            self._wake.clear()
            wait = LOOK
            try:
                wait = await self._remove_due()
            except ReactError:
                return          # The plugin is stopping.
            except Exception:
                self.log.exception("Reactions could not be taken away.")
            if wait > 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), wait)

    async def _remove_due(self) -> float:
        """Take away what is due. Returns the seconds until the next."""
        for row in await self._ask(self.store.due, time.time(), 50):
            await self._remove(*row)
        due = await self._ask(self.store.next_due)
        return LOOK if due is None else min(max(due - time.time(), 0), LOOK)

    @operation
    async def _ask(self, question, *values):
        return await question(*values)

    @operation
    async def _remove(self, message_id: int, channel_id: int, emoji: str, tries: int):
        guild = self.guild
        try:
            if guild is None:
                raise TimeoutError
            channel = guild.get_channel(channel_id) or guild.get_thread(channel_id) \
                or await self.bot.fetch_channel(channel_id)
            await channel.get_partial_message(message_id).remove_reaction(emoji, guild.me)
        except (discord.NotFound, discord.Forbidden):
            pass    # The message or channel is gone, or out of reach for good.
        except (discord.HTTPException, OSError, TimeoutError) as error:
            # An archived thread cannot be changed, and need not be opened again just for this.
            refused = isinstance(error, discord.HTTPException) and 400 <= error.status < 500 and error.status != 429
            if not refused and tries < MAX_TRIES:
                await self.store.postpone(message_id, emoji, time.time() + RETRY)
                return
        await self.store.removed(message_id, emoji)

    # ------------------------------------------------------------ explaining

    def _verdicts(self, known: list[dict], facts: rules.Facts, several: str) -> list[dict]:
        found, first = [], False
        for rule in known:
            reason = None if rule["enabled"] else "The rule is turned off."
            reason = reason or rules.reason_against(rule, facts)
            if reason is None:
                if first and several == "first":
                    reason = "A rule above it was first, and only the first one counts."
                first = True
            found.append({"id": rule["id"], "title": rules.title(rule), "reason": reason, "emojis": rule["emojis"],
                          "notes": [] if reason else self._limits(rule)})
        return found

    @staticmethod
    def _limits(rule: dict) -> list[str]:
        """What else decides whether and how a fitting message gets reactions."""
        found = []
        if rule["pick"]:
            found.append(f"{rule['pick']} of them at random")
        if rule["chance"] < 100:
            found.append(f"with a chance of {rule['chance']} %")
        if rule["every"]:
            found.append(f"at most one message every {rule['every']} seconds in each channel")
        return found

    @operation
    async def attempt(self, channel_id, text, kinds, who, reply) -> dict:
        """What the rules would do with a message that nobody has written. `who` is a role, "bot" or empty."""
        if not isinstance(text, str) or len(text) > 4000:
            raise ReactError("The message must be text with up to 4000 characters.")
        if not isinstance(kinds, list) or any(kind not in ("pictures", "files", "polls", "stickers") for kind in kinds):
            raise ReactError("There is no such kind of message.")
        if not isinstance(who, str) or not (who in ("", "bot") or rules.is_id(who)):
            raise ReactError("Choose who writes the message.")
        if not isinstance(reply, bool):
            raise ReactError("'reply' must be true or false.")
        channel = self._require_guild().get_channel(int(channel_id)) if rules.is_id(channel_id) else None
        if not isinstance(channel, PLACES):
            raise ReactError("Choose a channel.")
        found = rules.kinds_of(text)
        found = frozenset((found - {"text"} if kinds else found) | set(kinds))
        facts = rules.Facts(rules.places_of(channel), text, found, frozenset({who} - {"", "bot"}), who == "bot", reply)
        config = await self.settings.all()
        general = None
        if not config["active"]:
            general = "Auto React is turned off in the settings, so nothing happens."
        elif facts.places.intersection(self._paused(config["paused"])):
            general = "Reactions are paused in this channel, so nothing happens."
        elif str(config["ignored_role_id"]) in facts.roles:
            general = "Members with this role never get reactions, so nothing happens."
        return {"general": general, "rules": self._verdicts(self._parse(config["rules"]), facts, config["several"])}

    @operation
    async def explain(self, link: str, member) -> tuple[str | None, list[dict]]:
        """Why a message that exists got its reactions or not."""
        match = _LINK.fullmatch(link.strip())
        guild = self._require_guild()
        if match is None or int(match[1]) != guild.id:
            raise ReactError("Give the link of a message on this server, from Copy Message Link.")
        channel = guild.get_channel(int(match[2])) or guild.get_thread(int(match[2]))
        if channel is None or not hasattr(channel, "fetch_message") \
                or not channel.permissions_for(member).view_channel:
            raise ReactError("You or the bot cannot see that channel, or the thread is archived.")
        try:
            message = await channel.fetch_message(int(match[3]))
        except discord.NotFound:
            raise ReactError("That message does not exist any more.", 404) from None
        except discord.HTTPException:
            raise ReactError("The bot cannot read that message. It needs View Channel and Read Message History "
                             "there.") from None
        facts, config = rules.facts_of(message), await self.settings.all()
        general = self._general_reason(message, facts, config)
        return general, self._verdicts(self._parse(config["rules"]), facts, config["several"])

    # --------------------------------------------------------------- problems

    @staticmethod
    def missing(channel, me) -> list[str]:
        permissions = channel.permissions_for(me)
        return [label for key, label in NEEDED if not getattr(permissions, key)]

    def problems(self, rule: dict) -> list[str]:
        guild, found = self.guild, []
        if guild is None or not rule["enabled"]:
            return []
        own = {str(emoji.id) for emoji in guild.emojis if getattr(emoji, "available", True)}
        keys = [(emoji, emoji_key(emoji)) for emoji in rule["emojis"]]
        gone = [emoji for emoji, key in keys if key.isdecimal() and len(key) > 14 and key not in own]
        if gone:
            names = " ".join(re.sub(r"<a?:(\w+):\d+>", r":\1:", emoji) for emoji in gone)
            found.append(f"The server no longer has {names}. Choose another emoji.")
        found += [self.trouble[key] for emoji, key in keys if key in self.trouble and emoji not in gone]

        chosen = [guild.get_channel(int(channel_id)) for channel_id in rule["channels"]]
        if not rule["everywhere"] and None in chosen:
            found.append("All of its channels were deleted." if not any(chosen) else "One of its channels was deleted.")
        places = [channel for channel in self._places(guild) if self._covers(rule, channel)]
        if rule["everywhere"]:
            # What the bot cannot see is most likely private on purpose.
            places = [channel for channel in places if channel.permissions_for(guild.me).view_channel]
        elif any(chosen) and not places:
            found.append("Its channels hold nothing to react to, or all of them are left out.")
        lacking = [(channel, missing) for channel in places if (missing := self.missing(channel, guild.me))]
        for channel, missing in lacking[:3]:
            found.append(f"The bot needs {', '.join(missing)} in #{channel.name}.")
        if len(lacking) > 3:
            found.append(f"The same goes for {len(lacking) - 3} more channels.")
        refused = [self.trouble[channel.id] for channel in places if channel.id in self.trouble]
        found += refused if not lacking else []
        if rule["roles"] and not any(guild.get_role(int(role_id)) for role_id in rule["roles"]):
            found.append("The roles it asks for were deleted, so it fits nobody.")
        return found

    @staticmethod
    def _covers(rule: dict, channel) -> bool:
        places = rules.places_of(channel)
        return (rule["everywhere"] or bool(places.intersection(rule["channels"]))) \
            and not places.intersection(rule["except"])

    @staticmethod
    def _places(guild) -> list:
        return [channel for _, inside in guild.by_category() for channel in inside if isinstance(channel, PLACES)]

    # --------------------------------------------------------------- the page

    def _choices(self, guild) -> dict:
        channels = []
        for category, inside in guild.by_category():
            if category is not None:
                channels.append({"id": str(category.id), "name": category.name, "kind": "category", "group": ""})
            channels += [
                {"id": str(channel.id), "name": channel.name, "group": category.name if category else "",
                 "kind": "forum" if isinstance(channel, discord.ForumChannel) else
                         "text" if isinstance(channel, discord.TextChannel) else "voice"}
                for channel in inside if isinstance(channel, PLACES)
            ]
        return {
            "channels": channels,
            "roles": [{"id": str(role.id), "name": role.name} for role in sorted(guild.roles, reverse=True)
                      if not role.is_default()],
            "emojis": [{"text": str(emoji), "name": emoji.name, "url": str(emoji.url)} for emoji in guild.emojis
                       if getattr(emoji, "available", True)],
        }

    @operation
    async def overview(self) -> dict:
        guild, config, counts = self.guild, await self.settings.all(), await self.store.counts()
        known = self._parse(config["rules"])
        paused = [{"id": key, "until": until} for key, until in self._paused(config["paused"]).items()]
        return {
            "connected": guild is not None,
            "active": config["active"], "several": config["several"],
            "rules": [{**rule, "title": rules.title(rule), "problems": self.problems(rule),
                       "messages": counts.get(rule["id"], (0, 0))[0], "last": counts.get(rule["id"], (0, 0))[1]}
                      for rule in known],
            "paused": paused,
            "kinds": rules.KINDS, "who": rules.WHO,
            "limits": {"rules": MAX_RULES, "emojis": rules.MAX_EMOJIS, "words": rules.MAX_WORDS,
                       "word": rules.MAX_WORD, "name": rules.MAX_NAME, "places": rules.MAX_PLACES,
                       "roles": rules.MAX_ROLES, "every": rules.MAX_EVERY, "remove": rules.MAX_REMOVE,
                       "pause": MAX_PAUSE},
            **(self._choices(guild) if guild else {"channels": [], "roles": [], "emojis": []}),
        }
