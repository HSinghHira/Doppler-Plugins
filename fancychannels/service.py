"""Creates and renames channels and categories. Commands and the page share this."""

import asyncio
import hashlib
import json

import discord

from .emojis import groups
from .errors import ChannelError
from .fonts import FONTS, dress
from .layout import KINDS, MOST_IN_CATEGORY, Job, Plan
from .names import (
    GAPS,
    MAX_EMOJI,
    MAX_NAME,
    MAX_SEPARATOR,
    MAX_TEXT,
    PAIRS,
    SEPARATORS,
    STRICT,
    check_look,
    compose,
    take_apart,
)

NO_SEPARATOR = "none"
# Discord only offers these to servers with Community turned on.
COMMUNITY = frozenset({"announcement", "forum", "stage"})
MOST_CHANNELS = 500
PATIENCE = 20   # Seconds. Discord allows two new names in ten minutes, and discord.py would wait for the next one.


def kind_of(channel) -> str | None:
    if isinstance(channel, discord.CategoryChannel):
        return "category"
    if isinstance(channel, discord.VoiceChannel):
        return "voice"
    if isinstance(channel, discord.StageChannel):
        return "stage"
    if isinstance(channel, discord.ForumChannel):
        return "forum"
    if isinstance(channel, discord.TextChannel):
        return "announcement" if channel.is_news() else "text"
    return None


def missing(channel, who) -> list[str]:
    """What somebody needs before they can rename this channel, or add one to this category."""
    permissions = channel.permissions_for(who)
    needed = [("view_channel", "View Channel"), ("manage_channels", "Manage Channels")]
    if kind_of(channel) in ("voice", "stage"):
        needed.append(("connect", "Connect"))
    return [name for key, name in needed if not getattr(permissions, key)]


class ChannelService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self._creating = asyncio.Lock()
        self._renaming: set[int] = set()
        self._task: asyncio.Task | None = None
        self.job = Job()

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    # ---------------------------------------------------------------- reading

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise ChannelError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    async def standard(self) -> dict:
        """The look that new names start with."""
        separator, font, gap = [await self.settings.get(key) for key in ("separator", "font", "gap")]
        return {
            "emoji": "", "text": "", "separator": separator if separator in SEPARATORS else "",
            "font": font if font in FONTS else "normal", "gap": gap if gap in GAPS else "standard",
        }

    async def overview(self) -> dict:
        guild = self.guild
        channels = self._channels(guild) if guild else []
        return {
            "connected": guild is not None,
            "community": guild is not None and "COMMUNITY" in guild.features,
            "can_create": guild is not None and guild.me.guild_permissions.manage_channels,
            "kinds": [{"id": kind, "name": name, "community": kind in COMMUNITY} for kind, name in KINDS.items()],
            "channels": channels,
            "version": self._version(channels),
            "strict": sorted(STRICT),
            "progress": self.job.describe(),
            "fonts": [{"id": font, "name": name, "letters": letters} for font, (name, letters) in FONTS.items()],
            "separators": list(SEPARATORS),
            "pairs": list(PAIRS),
            "gaps": [{"id": gap, "name": name, "mark": mark} for gap, (name, mark) in GAPS.items()],
            "emojis": groups(),
            "standard": await self.standard(),
            "limits": {
                "name": MAX_NAME, "text": MAX_TEXT, "separator": MAX_SEPARATOR, "emoji": MAX_EMOJI,
                "channels": MOST_CHANNELS, "category": MOST_IN_CATEGORY,
            },
        }

    def _channels(self, guild) -> list[dict]:
        """Every channel and category, in the order Discord shows them."""
        found = []
        for category, channels in guild.by_category():
            for channel in ([category] if category else []) + list(channels):
                kind = kind_of(channel)
                # by_category() of an old cache can hold a category without its channels, never one twice.
                if kind is None or (kind == "category" and channel is not category):
                    continue
                found.append({
                    "id": str(channel.id), "name": channel.name, "kind": kind,
                    "category_id": str(category.id) if category and channel is not category else None,
                    "missing": missing(channel, guild.me), "look": take_apart(channel.name, kind),
                })
        return found

    @staticmethod
    def _version(channels: list[dict]) -> str:
        """Changes whenever a channel does, so that nobody applies a plan to a server that looks different by now."""
        shape = [[channel[key] for key in ("id", "category_id", "kind", "name")] for channel in channels]
        return hashlib.sha256(json.dumps(shape).encode()).hexdigest()[:16]

    # --------------------------------------------------------- whole layouts

    def apply(self, body: dict, by: str) -> dict:
        """Check a planned layout and start making it. `job` tells how far it is."""
        guild = self._require_guild()
        self._require_rest()
        if not guild.me.guild_permissions.manage_channels:
            raise ChannelError("The bot needs Manage Channels in Server Settings > Roles.", 403)
        channels = self._channels(guild)
        if body.get("version") != self._version(channels):
            raise ChannelError(
                "The server's channels were changed in the meantime. Press Refresh, which keeps the new channels in "
                "your plan, and try again.", 409,
            )
        sync = body.get("sync", False)
        if not isinstance(sync, bool):
            raise ChannelError("'sync' must be true or false.")
        plan = Plan(body.get("layout"), channels)
        if len(guild.channels) + plan.new > MOST_CHANNELS:
            raise ChannelError(f"A server can have at most {MOST_CHANNELS} channels and categories.")
        self.job = Job(plan.total)
        self._task = asyncio.create_task(self._work(guild, plan, sync, by), name="fancychannels-apply")
        return self.job.describe()

    def _require_rest(self):
        if self.job.running:
            raise ChannelError("The bot is still working on a layout. Try again when it is done.", 409)

    async def _work(self, guild, plan, sync: bool, by: str):
        job = self.job
        try:
            async with self._creating:
                await plan.carry_out(self, guild, job, sync, f"Fancy Channels, {by}")
        except ChannelError as error:
            job.problems.append(error.message)
        except Exception:
            self.log.exception("Making a planned layout failed.")
            job.problems.append("Something went wrong. The details are in the bot's log.")
        finally:
            job.running = False

    # --------------------------------------------------------------- creating

    async def create(self, look, kind, category_id: int | None, by: str, member=None):
        """Make a channel or category. `member` is who asked in Discord, and must be allowed to do it there."""
        if not isinstance(kind, str) or kind not in KINDS:
            raise ChannelError("Choose one of the offered channel types.")
        name = compose(check_look(look), kind)
        guild = self._require_guild()
        self._require_rest()
        if kind == "category" and category_id is not None:
            raise ChannelError("A category cannot be inside another one.")
        # One at a time, so that two clicks do not make two channels.
        async with self._creating:
            category = self._category(guild, category_id, member)
            self._check_space(guild, category)
            for channel in guild.channels:
                same_place = getattr(channel, "category_id", None) == category_id
                if channel.name == name and same_place and (kind == "category") == (kind_of(channel) == "category"):
                    raise ChannelError(f"{name} already exists there.", 409)
            return await self.ask_discord(self.make(guild, name, kind, category, f"Fancy Channels, {by}"), kind)

    def _category(self, guild, category_id: int | None, member):
        category = None
        if category_id is not None:
            category = guild.get_channel(category_id)
            if kind_of(category) != "category":
                raise ChannelError("That category does not exist any more. Use Refresh.", 404)
        for who, subject in ((member, "You need"), (guild.me, "The bot needs")):
            if who is None:
                continue
            if category is not None:
                lacking = missing(category, who)
            else:
                lacking = [] if who.guild_permissions.manage_channels else ["Manage Channels"]
            if lacking:
                where = f" in the category {category.name}" if category is not None else ""
                raise ChannelError(f"{subject} {' and '.join(lacking)}{where}.", 403)
        return category

    @staticmethod
    def _check_space(guild, category):
        if len(guild.channels) >= MOST_CHANNELS:
            raise ChannelError(f"The server already has {MOST_CHANNELS} channels, which is the most there can be.", 409)
        if category is not None and len(category.channels) >= MOST_IN_CATEGORY:
            raise ChannelError(
                f"The category {category.name} already has {MOST_IN_CATEGORY} channels, which is the most it can hold.",
                409,
            )

    @staticmethod
    def make(guild, name: str, kind: str, category, reason: str):
        # Without permissions of its own, Discord gives a new channel those of its category.
        if kind == "category":
            return guild.create_category(name, reason=reason)
        place = {"category": category, "reason": reason}
        if kind == "voice":
            return guild.create_voice_channel(name, **place)
        if kind == "stage":
            return guild.create_stage_channel(name, **place)
        if kind == "forum":
            return guild.create_forum(name, **place)
        return guild.create_text_channel(name, news=kind == "announcement", **place)

    # --------------------------------------------------------------- renaming

    async def rename(self, channel_id: int, look, by: str, member=None):
        """Give a channel or category another name. Returns it and its name from before."""
        look = check_look(look)
        guild = self._require_guild()
        channel = guild.get_channel(channel_id)
        kind = kind_of(channel)
        if kind is None:
            raise ChannelError("That channel does not exist any more. Use Refresh.", 404)
        self._require_rest()
        for who, subject in ((member, "You need"), (guild.me, "The bot needs")):
            if who is not None and (lacking := missing(channel, who)):
                raise ChannelError(f"{subject} {' and '.join(lacking)} in {channel.name}.", 403)
        return await self.give_name(channel, compose(look, kind), f"Fancy Channels, {by}")

    async def give_name(self, channel, name: str, reason: str):
        before = channel.name
        if name == before:
            raise ChannelError("The channel already has that name.")
        if channel.id in self._renaming:
            raise ChannelError("This channel is being renamed already.", 409)
        self._renaming.add(channel.id)
        try:
            changed = await self.ask_discord(channel.edit(name=name, reason=reason), kind_of(channel))
        finally:
            self._renaming.discard(channel.id)
        return changed or channel, before

    def look_of(self, channel) -> dict:
        kind = kind_of(channel)
        if kind is None:
            raise ChannelError("That channel cannot be renamed.")
        return take_apart(channel.name, kind)

    # ---------------------------------------------------------------- Discord

    @staticmethod
    async def ask_discord(request, kind: str, patience: int = PATIENCE):
        try:
            async with asyncio.timeout(patience):
                return await request
        except TimeoutError:
            raise ChannelError(
                "Discord makes the bot wait. It only allows two new names for a channel in 10 minutes, so try again "
                "later.", 429,
            ) from None
        except discord.Forbidden:
            raise ChannelError(
                "Discord did not allow it. The bot needs Manage Channels, and in a category also every permission "
                "that the category gives to somebody.", 403,
            ) from None
        except discord.NotFound:
            raise ChannelError("That channel does not exist any more. Use Refresh.", 404) from None
        except discord.HTTPException as error:
            if error.status == 400:
                hint = " This type needs a server with Community turned on." if kind in COMMUNITY else ""
                raise ChannelError(f"Discord did not accept this channel.{hint}") from None
            raise ChannelError("Discord could not do it right now. Try again in a moment.", 502) from None


def separator_choices() -> tuple[tuple[str, str], ...]:
    """For settings and commands: the stored value and a label with an example."""
    example = dress("Name", "bold")
    return (
        (NO_SEPARATOR, f"None: 📢{example}"),
        *((s, f"{s[0]}📢{s[1]}{example}" if s in PAIRS else f"📢{s}{example}") for s in SEPARATORS),
    )
