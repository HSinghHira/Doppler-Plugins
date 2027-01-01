"""Creates the counter channels and keeps their names up to date. Commands and the page share this."""

import asyncio
import contextlib
import math
import time
from collections import deque

import discord

from .errors import StatsError
from .names import DIGITS, FORMATS, MAX_TEMPLATE, check_template, fill, last_number, learn, number_in, show
from .stats import KINDS, PRESETS, count, standard_template
from .store import Store

CATEGORY_NAME = "📊 SERVER STATS"
MOST_COUNTERS = 20
MOST_CHANNELS = 500
MOST_IN_CATEGORY = 50
NEEDED = (("view_channel", "View Channel"), ("manage_channels", "Manage Channels"), ("connect", "Connect"))
# Discord allows two new names for a channel in ten minutes. discord.py would silently wait for the next one.
RENAMES, WINDOW = 2, 610
PATIENCE = 20
ONLINE_LASTS = 240
REASON = "Server Stats"


def missing(permissions: discord.Permissions) -> list[str]:
    return [name for key, name in NEEDED if not getattr(permissions, key)]


async def ask_discord(request, patience: int = PATIENCE):
    try:
        async with asyncio.timeout(patience):
            return await request
    except TimeoutError:
        raise StatsError("Discord makes the bot wait. Try again in 10 minutes.", 429) from None
    except discord.Forbidden:
        raise StatsError(
            "Discord did not allow it. The bot needs View Channel, Manage Channels and Connect.", 403
        ) from None
    except discord.NotFound:
        raise StatsError("That channel does not exist any more. Use Refresh.", 404) from None
    except discord.HTTPException as error:
        if error.status == 400:
            raise StatsError("Discord did not accept this name. Try another one.") from None
        raise StatsError("Discord could not do it right now. Try again in a moment.", 502) from None


class StatsService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.stopping = False
        self._busy = False
        self.problems: dict[int, str] = {}   # By counter, why its last update did not work.
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._next = 0.0
        self._renames: dict[int, deque] = {}
        self._replaced: dict[int, str] = {}   # By channel, its name until discord.py hears of the new one.
        self._refused: dict[int, tuple[str, str]] = {}   # By channel, a name that Discord stored differently.
        self._online: tuple[float, int | None] | None = None

    async def start(self):
        await self.store.migrate()

    def begin(self):
        self._task = asyncio.create_task(self._run(), name="serverstats-update")

    async def stop(self):
        self.stopping = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        try:
            # Let a running change finish before Doppler closes the database.
            async with asyncio.timeout(5), self._lock:
                pass
        except TimeoutError:
            self.log.warning("Stopped while a channel was still being changed.")

    def _check_running(self):
        if self.stopping:
            raise StatsError("The plugin is restarting. Try again in a moment.", 503)

    @contextlib.asynccontextmanager
    async def _exclusive(self):
        """One change at a time, so that two clicks do not make two channels."""
        async with self._lock:
            self._check_running()
            yield

    # ---------------------------------------------------------------- reading

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise StatsError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    async def _shown(self, number: int) -> str:
        style, digits = await self.settings.get("number_format"), await self.settings.get("digits")
        return show(number, style if style in FORMATS else "comma", digits if digits in DIGITS else "normal")

    async def _interval(self) -> int:
        return min(max(await self.settings.get("interval"), 5), 1440)

    async def _count_online(self, guild) -> int | None:
        """Asked from Discord, because the bot cannot see who is online. Kept for a few minutes."""
        if self._online is None or time.monotonic() - self._online[0] > ONLINE_LASTS:
            try:
                fetched = await ask_discord(self.bot.fetch_guild(guild.id, with_counts=True), 10)
                number = fetched.approximate_presence_count
            except StatsError:
                number = None
            self._online = (time.monotonic(), number)
        return self._online[1]

    async def _number(self, guild, kind: str, role_id: int, counters: list[dict]) -> int | None:
        online = await self._count_online(guild) if kind == "online" else None
        role = guild.get_role(role_id) if role_id else None
        return count(guild, kind, role, {counter["channel_id"] for counter in counters}, online)

    def _wait(self, channel_id: int) -> float:
        """Seconds until Discord accepts another name for this channel."""
        done = self._renames.get(channel_id, ())
        return max(0.0, done[0] + WINDOW - time.monotonic()) if len(done) == RENAMES else 0.0

    def _current_name(self, channel, counter: dict) -> str:
        if self._replaced.get(channel.id) == channel.name:
            return counter["name"]
        self._replaced.pop(channel.id, None)
        return channel.name

    def _trouble(self, guild) -> list[str]:
        lacking = missing(guild.me.guild_permissions)
        return [f"The bot needs {', '.join(lacking)} in Server Settings > Roles."] if lacking else []

    async def describe(self) -> list[dict]:
        """Every counter in the order Discord shows them."""
        guild = self._require_guild()
        self._check_running()
        counters, found = await self.store.all(), []
        for counter in counters:
            channel, role = guild.get_channel(counter["channel_id"]), guild.get_role(counter["role_id"])
            number = await self._number(guild, counter["kind"], counter["role_id"], counters)
            wanted = None if number is None else fill(counter["template"], await self._shown(number))
            name = self._current_name(channel, counter) if channel else counter["name"]
            settled = wanted in (None, name) or self._refused.get(counter["channel_id"]) == (wanted, name)
            problem = self.problems.get(counter["id"])
            if channel is None:
                problem = "The channel was deleted or is hidden from the bot."
            elif counter["role_id"] and role is None:
                problem = "The role was deleted, so the number no longer changes."
            found.append({
                "id": counter["id"], "kind": counter["kind"], "label": KINDS[counter["kind"]].name,
                "role": role.name if role else None, "template": counter["template"], "name": name,
                "channel_id": str(counter["channel_id"]), "missing": channel is None, "problem": problem,
                "next": None if settled or channel is None else wanted,
                "wait_minutes": math.ceil(self._wait(counter["channel_id"]) / 60),
                "order": [channel.category.position if channel.category else -1, channel.position, channel.id]
                if channel else [math.inf],
            })
        found.sort(key=lambda counter: counter["order"])
        return [{key: value for key, value in counter.items() if key != "order"} for counter in found]

    async def overview(self) -> dict:
        guild = self.guild
        result = {
            "connected": guild is not None, "counters": [], "kinds": [], "roles": [], "presets": [], "trouble": [],
            "category": CATEGORY_NAME, "updating": self.updating, "interval": await self._interval(),
            "next_minutes": max(0, math.ceil((self._next - time.monotonic()) / 60)),
            "limits": {"counters": MOST_COUNTERS, "template": MAX_TEMPLATE},
        }
        if guild is None:
            return result
        counters = await self.describe()
        rows = await self.store.all()
        shown = {}
        for kind in KINDS:
            number = None if kind == "role" else await self._number(guild, kind, 0, rows)
            shown[kind] = None if number is None else await self._shown(number)
        roles = []
        for role in sorted(guild.roles, reverse=True):
            if not role.is_default():
                number = count(guild, "role", role, set(), None)
                roles.append({
                    "id": str(role.id), "name": role.name, "template": standard_template("role", role),
                    "shown": None if number is None else await self._shown(number),
                })
        category = await self._category(guild)
        return result | {
            "category": category.name if category else CATEGORY_NAME, "counters": counters, "roles": roles,
            "trouble": self._trouble(guild),
            "kinds": [
                {"id": kind, "name": about.name, "group": about.group, "hint": about.hint, "template": about.template,
                 "shown": shown[kind]} for kind, about in KINDS.items()
            ],
            "presets": [{"id": preset, "name": name, "kinds": list(kinds)}
                        for preset, (name, kinds) in PRESETS.items()],
        }

    # --------------------------------------------------------------- creating

    async def _category(self, guild) -> discord.CategoryChannel | None:
        """The category this plugin made, if it still exists."""
        channel = guild.get_channel(await self.settings.get("category_id"))
        return channel if isinstance(channel, discord.CategoryChannel) else None

    @staticmethod
    def _locked(guild, category=None) -> dict:
        """Nobody can join. Who can see the channel is taken from the category."""
        rules = {}
        for target, rule in (category.overwrites if category else {}).items():
            if rule.view_channel is not None:
                rules[target] = discord.PermissionOverwrite(view_channel=rule.view_channel)
        rules.setdefault(guild.default_role, discord.PermissionOverwrite()).connect = False
        rules[guild.me] = discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True)
        return rules

    async def _make_channel(self, guild, name: str, by: str) -> discord.VoiceChannel:
        if trouble := self._trouble(guild):
            raise StatsError(trouble[0], 403)
        category = await self._category(guild)
        if len(guild.channels) + (category is None) >= MOST_CHANNELS:
            raise StatsError(f"A server can have at most {MOST_CHANNELS} channels and categories.", 409)
        if category is None:
            category = await ask_discord(guild.create_category(
                CATEGORY_NAME, overwrites=self._locked(guild), position=0, reason=f"{REASON}, {by}"
            ))
            await self.settings.set("category_id", category.id)
        elif len(category.channels) >= MOST_IN_CATEGORY:
            raise StatsError(f"The category {category.name} is full. It can hold {MOST_IN_CATEGORY} channels.", 409)
        return await ask_discord(guild.create_voice_channel(
            name, category=category, overwrites=self._locked(guild, category), reason=f"{REASON}, {by}"
        ))

    async def _first_name(self, guild, template: str, kind: str, role_id: int, counters: list[dict]) -> str:
        number = await self._number(guild, kind, role_id, counters)
        if number is None:
            raise StatsError("Discord has not sent this number yet. Try again in a minute.", 503)
        return fill(template, await self._shown(number))

    async def add(self, kind, role_id: int, template, by: str) -> str:
        """Make one counter. Without a template it gets the standard name. Returns the channel's name."""
        if not isinstance(kind, str) or kind not in KINDS:
            raise StatsError("Choose one of the offered statistics.")
        guild, role = self._require_guild(), None
        if kind == "role":
            role = guild.get_role(role_id)
            if role is None or role.is_default():
                raise StatsError("Choose the role to count.")
        else:
            role_id = 0
        template = check_template(standard_template(kind, role) if template is None else template)
        async with self._exclusive():
            return await self._add(guild, kind, role_id, template, by)

    async def _add(self, guild, kind: str, role_id: int, template: str, by: str) -> str:
        counters = await self.store.all()
        if any((counter["kind"], counter["role_id"]) == (kind, role_id) for counter in counters):
            raise StatsError("There is already a counter for this.", 409)
        if len(counters) >= MOST_COUNTERS:
            raise StatsError(f"There can be at most {MOST_COUNTERS} counters.", 409)
        name = await self._first_name(guild, template, kind, role_id, counters)
        channel = await self._make_channel(guild, name, by)
        try:
            await self.store.add(channel.id, kind, role_id, template, channel.name)
        except Exception:
            # Nobody would ever update this channel.
            with contextlib.suppress(StatsError):
                await ask_discord(channel.delete(reason=REASON))
            raise
        return channel.name

    async def setup(self, preset, by: str) -> list[str]:
        """Make the counters of a template that do not exist yet."""
        if not isinstance(preset, str) or preset not in PRESETS:
            raise StatsError("Choose one of the offered templates.")
        guild = self._require_guild()
        made = []
        async with self._exclusive():
            present = {counter["kind"] for counter in await self.store.all()}
            wanted = [kind for kind in PRESETS[preset][1] if kind not in present]
            if not wanted:
                raise StatsError("You already have all counters of this template.", 409)
            for kind in wanted:
                try:
                    made.append(await self._add(guild, kind, 0, standard_template(kind), by))
                except StatsError as error:
                    if not made:
                        raise
                    raise StatsError(
                        f"Created {len(made)} of {len(wanted)} counters, then stopped: {error.message}", error.status
                    ) from None
        return made

    async def restore(self, counter_id: int, by: str) -> str:
        """Make the channel of a counter again after it was deleted."""
        guild = self._require_guild()
        async with self._exclusive():
            counter = await self._find(counter_id)
            if guild.get_channel(counter["channel_id"]) is not None:
                raise StatsError("The channel exists already. Use Refresh.", 409)
            name = await self._first_name(
                guild, counter["template"], counter["kind"], counter["role_id"], await self.store.all()
            )
            channel = await self._make_channel(guild, name, by)
            await self.store.save({**counter, "channel_id": channel.id, "name": channel.name})
            self.problems.pop(counter_id, None)
            return channel.name

    async def _find(self, counter_id: int) -> dict:
        counter = await self.store.get(counter_id)
        if counter is None:
            raise StatsError("That counter does not exist any more. Use Refresh.", 404)
        return counter

    # --------------------------------------------------------------- changing

    async def edit(self, counter_id: int, template) -> str:
        """Change the text around the number. Returns what happened, in words."""
        template = check_template(template)
        guild = self._require_guild()
        async with self._exclusive():
            counter = await self._find(counter_id)
            await self.store.save({**counter, "template": template})
            counter["template"] = template
            await self._refresh(guild, counter, await self.store.all())
            channel = guild.get_channel(counter["channel_id"])
            if channel is None:
                return "Saved. The channel itself no longer exists."
            if problem := self.problems.get(counter_id):
                return f"Saved, but the channel still has its old name: {problem}"
            if wait := self._wait(channel.id):
                wanted = await self._number(guild, counter["kind"], counter["role_id"], await self.store.all())
                if wanted is not None and fill(template, await self._shown(wanted)) != counter["name"]:
                    return (f"Saved. Discord allows two new names in 10 minutes, so the channel changes after about "
                            f"{math.ceil(wait / 60)} minutes.")
            return "Saved."

    async def remove(self, counter_id: int, by: str):
        """Delete a counter and its channel."""
        guild = self._require_guild()
        async with self._exclusive():
            await self._remove(guild, await self._find(counter_id), by)

    async def remove_channel(self, channel_id: int, by: str) -> str:
        guild = self._require_guild()
        async with self._exclusive():
            counter = await self.store.by_channel(channel_id)
            if counter is None:
                raise StatsError("That channel is not a counter.", 404)
            await self._remove(guild, counter, by)
            return counter["name"]

    async def _remove(self, guild, counter: dict, by: str):
        channel = guild.get_channel(counter["channel_id"])
        if channel is not None:
            if lacking := missing(channel.permissions_for(guild.me)):
                raise StatsError(f"The bot needs {', '.join(lacking)} in {channel.name}.", 403)
            try:
                await ask_discord(channel.delete(reason=f"{REASON}, {by}"))
            except StatsError as error:
                if error.status != 404:
                    raise
        await self._forget(counter)

    async def _forget(self, counter: dict):
        await self.store.delete(counter["id"])
        self.problems.pop(counter["id"], None)
        for memory in (self._renames, self._replaced, self._refused):
            memory.pop(counter["channel_id"], None)

    async def remove_all(self, by: str) -> int:
        """Delete every counter, and the category if nothing else is in it."""
        guild = self._require_guild()
        async with self._exclusive():
            counters = await self.store.all()
            for counter in counters:
                await self._remove(guild, counter, by)
            category = await self._category(guild)
            gone = {counter["channel_id"] for counter in counters}
            if category is not None and all(channel.id in gone for channel in category.channels):
                with contextlib.suppress(StatsError):   # An empty category does no harm.
                    await ask_discord(category.delete(reason=f"{REASON}, {by}"))
                    await self.settings.set("category_id", 0)
            return len(counters)

    # --------------------------------------------------------------- updating

    async def _run(self):
        await self.bot.wait_until_ready()
        while True:
            self._wake.clear()
            try:
                await self.update()
            except Exception:
                self.log.exception("Updating the counters failed. The next attempt follows as usual.")
            seconds = await self._interval() * 60
            self._next = time.monotonic() + seconds
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(seconds):
                    await self._wake.wait()

    @property
    def updating(self) -> bool:
        return self._busy or self._wake.is_set()

    def update_soon(self):
        self._require_guild()
        self._check_running()
        self._wake.set()

    async def update(self):
        """Bring every channel's name up to date, as far as Discord allows."""
        self._busy = True
        try:
            guild = self.guild
            if guild is None:
                return
            for listed in await self.store.all():
                # Others get a turn between two channels.
                async with self._exclusive():
                    counter = await self.store.get(listed["id"])
                    if counter is not None:
                        await self._refresh(guild, counter, await self.store.all())
        finally:
            self._busy = False

    async def _refresh(self, guild, counter: dict, counters: list[dict]):
        """Rename one channel if its number or text changed. `counter` is changed to match."""
        channel = guild.get_channel(counter["channel_id"])
        if channel is None:
            return
        self.problems.pop(counter["id"], None)
        number = await self._number(guild, counter["kind"], counter["role_id"], counters)
        # Discord may be slow to answer, so look at the name only now.
        name = self._current_name(channel, counter)
        if name != counter["name"]:
            if number_in(name, counter["template"]) is None:
                # Somebody renamed the channel in Discord. Keep their text and put the number back into it.
                shown = number_in(counter["name"], counter["template"]) or last_number(counter["name"])
                counter["template"] = learn(name, shown)
            counter["name"] = name
            await self.store.save(counter)
        if number is None:
            if not counter["role_id"]:
                self.problems[counter["id"]] = "Discord has not sent this number yet. The bot keeps trying."
            return
        wanted = fill(counter["template"], await self._shown(number))
        if name == wanted or self._refused.get(channel.id) == (wanted, name) or self._wait(channel.id):
            return
        if lacking := missing(channel.permissions_for(guild.me)):
            self.problems[counter["id"]] = f"The bot needs {', '.join(lacking)} in this channel."
            return
        renames = self._renames.setdefault(channel.id, deque(maxlen=RENAMES))
        renames.append(time.monotonic())
        try:
            changed = await ask_discord(channel.edit(name=wanted, reason=REASON))
        except StatsError as error:
            self.problems[counter["id"]] = error.message
            if error.status == 429:
                renames.extend([time.monotonic()] * RENAMES)
            return
        result = changed.name if changed is not None else wanted
        if result != wanted:
            self._refused[channel.id] = (wanted, result)
        if channel.name != result:
            self._replaced[channel.id] = channel.name
        counter["name"] = result
        await self.store.save(counter)

    # ------------------------------------------------- what people do in Discord

    async def renamed(self, before, after):
        """A name changed. If that was not this plugin, the text around the number is now what they typed."""
        if before.name == after.name or self.stopping:
            return
        if self._replaced.get(after.id) != after.name:
            self._replaced.pop(after.id, None)
        async with self._exclusive():
            counter = await self.store.by_channel(after.id)
            if counter is not None:
                await self._refresh(after.guild, counter, await self.store.all())

    async def deleted(self, channel):
        """Somebody deleted a counter's channel, which is how people get rid of a counter."""
        if self.stopping:
            return
        async with self._exclusive():
            counter = await self.store.by_channel(channel.id)
            if counter is not None:
                await self._forget(counter)
                self.log.info("The channel of the counter '%s' was deleted, so it is no longer updated.",
                              KINDS[counter["kind"]].name)
