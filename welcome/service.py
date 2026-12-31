"""Who is welcomed, and when. Events, commands and the background task all end up here."""

import asyncio
import functools
import io
import time
from collections import deque
from weakref import WeakValueDictionary

import discord

from .cards import Cards
from .errors import WelcomeError
from .messages import MAX_LENGTH, compose, fill_in, parse_color, usable_image
from .store import Store

VERIFIER_ID = "verifier"

# A welcome that comes later than this looks odd, so it is left out.
TOO_LATE = 24 * 60 * 60
# Per minute, for each kind. During a raid the channel stays readable, and
# whoever is removed before their turn is never announced.
MAX_PER_MINUTE = 10


class Limit:
    def __init__(self, amount: int = MAX_PER_MINUTE, seconds: float = 60.0):
        self.amount, self.seconds = amount, seconds
        self._taken: deque[float] = deque()

    def take(self) -> bool:
        now = time.monotonic()
        while self._taken and now - self._taken[0] >= self.seconds:
            self._taken.popleft()
        if len(self._taken) >= self.amount:
            return False
        self._taken.append(now)
        return True


def has_role(member, role_id: int) -> bool:
    return any(role.id == role_id for role in member.roles)


def joined_at(member) -> int:
    return int(member.joined_at.timestamp()) if member.joined_at else 0


def operation(method):
    """Refuse new work once the plugin is stopping, and let teardown wait for the rest.

    Only for methods called from outside the service: one that started may finish.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        if self.stopping:
            raise WelcomeError("Welcome is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    return wrapper


class WelcomeService:
    def __init__(self, plugin):
        self.bot = plugin.bot
        self.log = plugin.log
        self.settings = plugin.settings
        self.store = Store(plugin.ctx.db)
        self.cards = Cards(self.store, plugin.ctx.data_dir, plugin.log)
        self.stopping = False
        self.failure: str | None = None  # Discord's last refusal, for the status.
        self._logged: str | None = None
        self.welcomes = Limit()
        self.goodbyes = Limit()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._locks: WeakValueDictionary = WeakValueDictionary()

    async def start(self):
        await self.store.migrate()

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a message was still being sent.")

    def _lock(self, user_id: int) -> asyncio.Lock:
        return self._locks.setdefault(user_id, asyncio.Lock())

    def note_failure(self, message: str):
        """Log a problem once, not again for every member it affects."""
        if message != self._logged:
            self.log.warning("%s", message)
            self._logged = message

    # ------------------------------------------------------------------ setup

    @property
    def guild(self) -> discord.Guild | None:
        """The one server this bot serves, or None while its members are not known yet."""
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        return guild if guild is not None and guild.chunked else None

    @staticmethod
    def _style(config: dict, kind: str) -> str:
        """"image", "card" or "text"."""
        if kind == "goodbye" and config["goodbye_style"] != "same":
            return config["goodbye_style"]
        return config["style"]

    @classmethod
    def _channel(cls, guild, config: dict, kind: str) -> discord.TextChannel:
        """Where to post, or a WelcomeError that says what is wrong."""
        channel = guild.get_channel(config[f"{kind}_channel_id"])
        if channel is None:
            raise WelcomeError(f"The {kind} channel no longer exists, or the bot cannot see it. Choose another one.")
        if not isinstance(channel, discord.TextChannel):
            raise WelcomeError(f"The {kind} channel must be a normal text channel.")
        permissions = channel.permissions_for(guild.me)
        needed = [("view_channel", "View Channel"), ("send_messages", "Send Messages")]
        style = cls._style(config, kind)
        if style == "image":
            needed.append(("attach_files", "Attach Files"))
        elif style == "card":
            needed.append(("embed_links", "Embed Links"))
        missing = [name for attribute, name in needed if not getattr(permissions, attribute)]
        if missing:
            raise WelcomeError(f"In {channel.mention}, the bot is missing: {', '.join(missing)}.")
        return channel

    @staticmethod
    def _posts(config: dict, kind: str) -> bool:
        return bool(config[f"{kind}_channel_id"] and config[f"{kind}_message"].strip())

    def _welcomes(self, config: dict) -> bool:
        return self._posts(config, "welcome") or bool(config["dm_message"].strip())

    @staticmethod
    def _wait_problem(guild, config: dict) -> str | None:
        """Why nobody can be welcomed at the moment, or None."""
        if config["welcome_when"] != "role":
            return None
        role = guild.get_role(config["wait_role_id"]) if config["wait_role_id"] else None
        if role is None:
            return "Choose the role to wait for in the settings. Until then, nobody is welcomed."
        if role.is_default():
            return "The role to wait for cannot be @everyone. Until you change it, nobody is welcomed."
        return None

    def _problems(self, guild, config: dict) -> list[str]:
        found = []
        for kind in ("welcome", "goodbye"):
            if not config[f"{kind}_channel_id"]:
                continue
            if not config[f"{kind}_message"].strip():
                found.append(f"The {kind} message is empty, so none is posted.")
                continue
            try:
                self._channel(guild, config, kind)
            except WelcomeError as error:
                found.append(error.message)
        for key, name in (
            ("welcome_message", "welcome"), ("goodbye_message", "goodbye"), ("dm_message", "private welcome"),
        ):
            if len(config[key]) > MAX_LENGTH:
                found.append(f"The {name} message is longer than {MAX_LENGTH} characters. The rest is cut off.")
        if "card" in (self._style(config, "welcome"), self._style(config, "goodbye")):
            if parse_color(config["card_color"]) is None:
                found.append("The simple card's colour is not a code such as #4f46e5, so the default colour is used.")
            if config["image_url"].strip() and not usable_image(config["image_url"].strip()):
                found.append("The welcome image is not an https:// address, so it is left out.")
        if self._welcomes(config):
            found.append(self._wait_problem(guild, config))
            # Installed rather than running, as Verifier may only be off for a moment.
            if config["welcome_when"] != "role" and VERIFIER_ID in self.bot.plugins.manifests:
                found.append(
                    "Verifier is installed, but people are welcomed before they are verified. To change that, set "
                    "\"Welcome members\" to wait for a role and choose Verifier's verified role."
                )
        return list(dict.fromkeys(problem for problem in found if problem))

    # ---------------------------------------------------------------- sending

    async def _compose(self, config: dict, kind: str, member) -> dict:
        welcome, style = kind == "welcome", self._style(config, kind)
        message = compose(
            config[f"{kind}_message"], member, card=style == "card", color=config["card_color"],
            image=config["image_url"].strip() if welcome else "", ping=welcome and config["ping"],
        )
        if style == "image":
            try:
                picture = await self.cards.for_member(kind, member)
            except Exception:
                # The words matter more than the picture.
                self.log.exception("The %s card could not be drawn. Only its text is posted.", kind)
            else:
                message["file"] = discord.File(
                    io.BytesIO(picture), f"{kind}.png", description=f"{kind.capitalize()} card for {member.name}"
                )
        return message

    async def _post(self, config: dict, kind: str, member):
        channel = self._channel(member.guild, config, kind)
        try:
            await channel.send(**await self._compose(config, kind, member))
        except discord.Forbidden as error:
            self.failure = (
                f"Discord did not allow the {kind} message in {channel.mention}. Check the bot's permissions there."
            )
            raise WelcomeError(self.failure) from error
        except discord.HTTPException as error:
            self.failure = f"Discord did not accept the {kind} message (error {error.status}, code {error.code})."
            raise WelcomeError(self.failure) from error
        self.failure = self._logged = None

    async def _send_private(self, config: dict, member):
        message = compose(config["dm_message"], member, card=False, color="")
        try:
            await member.send(**message)
        except discord.HTTPException:
            self.log.debug("Member %s does not accept direct messages.", member.id)

    def _may_be_welcomed(self, member, config: dict) -> bool:
        if member.pending or self._wait_problem(member.guild, config):
            return False
        return config["welcome_when"] != "role" or has_role(member, config["wait_role_id"])

    async def _settle(self, member, since: int) -> bool:
        """Welcome a newcomer if it is time. False means the limit was reached.

        `since` is when they became ready, in case that was not noted before.
        """
        newcomer = await self.store.get(member.id)
        config = await self.settings.all()
        if newcomer is None or newcomer["done"] or not self._may_be_welcomed(member, config):
            return True
        ready_at = newcomer["ready_at"]
        if ready_at is None:
            ready_at = since
            await self.store.ready(member.id, ready_at)
        if not self._welcomes(config) or time.time() - ready_at > TOO_LATE:
            await self.store.finish(member.id)
            return True
        posts = self._posts(config, "welcome")
        if posts:
            self._channel(member.guild, config, "welcome")  # Do not use up the limit when it cannot work.
        if not self.welcomes.take():
            return False
        if posts:
            await self._post(config, "welcome", member)
        await self.store.finish(member.id)
        if config["dm_message"].strip():
            await self._send_private(config, member)
        return True

    # ----------------------------------------------------------------- events

    @operation
    async def joined(self, member):
        async with self._lock(member.id):
            await self.store.start(member.id, joined_at(member))
            await self._settle(member, int(time.time()))

    @operation
    async def updated(self, before, after):
        config = await self.settings.all()
        role_id = config["wait_role_id"]
        got_role = (
            config["welcome_when"] == "role" and not has_role(before, role_id) and has_role(after, role_id)
        )
        if not got_role and not (before.pending and not after.pending):
            return
        async with self._lock(after.id):
            # Whoever is not on the list was here before the plugin. Giving all
            # of them the role at once must not announce the whole server.
            await self._settle(after, int(time.time()))

    @operation
    async def left(self, member):
        async with self._lock(member.id):
            newcomer = await self.store.get(member.id)
            await self.store.forget(member.id)
            config = await self.settings.all()
            if not self._posts(config, "goodbye"):
                return
            if newcomer is not None:
                known = newcomer["done"]
            else:
                known = config["welcome_when"] != "role" or has_role(member, config["wait_role_id"])
            # Somebody who never got in is not announced on the way out either.
            if known and self.goodbyes.take():
                await self._post(config, "goodbye", member)

    # ------------------------------------------------------------- background

    @operation
    async def catch_up(self):
        """Welcome who came while the bot was away, and whoever it did not work for yet."""
        guild = self.guild
        if guild is None:
            return
        now = int(time.time())
        installed_at, last_seen = await self.store.times()
        known = await self.store.all()
        for member in sorted(guild.members, key=joined_at):
            if self.stopping:
                return
            newcomer = known.get(member.id)
            if newcomer is None:
                missed = joined_at(member) >= installed_at
            else:
                missed = newcomer["joined_at"] != joined_at(member)
            if member.bot or (not missed and (newcomer is None or newcomer["done"])):
                continue
            async with self._lock(member.id):
                if guild.get_member(member.id) is None:
                    continue
                if missed:
                    current = await self.store.get(member.id)
                    if current is None or current["joined_at"] != joined_at(member):
                        await self.store.start(member.id, joined_at(member))
                # The earliest it can have been, so that nobody is welcomed
                # weeks late when the plugin was off for that long.
                by_role = (await self.settings.get("welcome_when")) == "role"
                since = max(last_seen, joined_at(member)) if by_role and not missed else joined_at(member)
                try:
                    if not await self._settle(member, since):
                        break
                except WelcomeError as error:
                    self.note_failure(error.message)
                    break
        for user_id in known:
            async with self._lock(user_id):
                if guild.get_member(user_id) is None:
                    await self.store.forget(user_id)
        await self.store.seen(now)

    async def run(self, interval: float = 60.0):
        """The background task. It must not hold up setup(), so it waits here."""
        await self.bot.wait_until_ready()
        while not self.stopping:
            try:
                await self.catch_up()
            except WelcomeError:
                return  # The plugin is stopping.
            except Exception:
                self.log.exception("Catching up with new members failed. It will be tried again.")
            await asyncio.sleep(interval)

    # --------------------------------------------------------------- commands

    @operation
    async def status(self) -> str:
        guild = self.guild
        if guild is None:
            raise WelcomeError("The bot is still connecting to Discord. Try again in a moment.")
        config = await self.settings.all()

        def place(kind: str) -> str:
            return f"<#{config[f'{kind}_channel_id']}>" if self._posts(config, kind) else "off"

        when = "when they join"
        if config["welcome_when"] == "role":
            when = f"once they have <@&{config['wait_role_id']}>" if config["wait_role_id"] else "after another role"
        lines = [
            f"**Welcome messages:** {place('welcome')}",
            f"**Private welcome messages:** {'on' if config['dm_message'].strip() else 'off'}",
            f"**Members are welcomed:** {when}",
            f"**Goodbye messages:** {place('goodbye')}",
        ]
        if self._welcomes(config):
            lines.append(f"**Newcomers not welcomed yet:** {await self.store.waiting()}")
        elif not self._posts(config, "goodbye"):
            lines.append("⚠️ Nothing is posted yet. Choose a channel for Welcome on the dashboard.")
        problems = self._problems(guild, config)
        if self.failure:
            problems.append(f"The last message failed: {self.failure}")
        return "\n".join(lines + [f"⚠️ {problem}" for problem in problems])

    @operation
    async def preview(self, kind: str, member) -> dict:
        """What to show for /welcome preview."""
        config = await self.settings.all()
        key = {"welcome": "welcome_message", "goodbye": "goodbye_message", "private": "dm_message"}.get(kind)
        if key is None:
            raise WelcomeError("Choose one of the messages from the list.")
        if not config[key].strip():
            raise WelcomeError("That message is empty. You can write it on the dashboard.")
        if kind == "private":
            message = compose(config[key], member, card=False, color="")
        else:
            message = await self._compose(config, kind, member)
        del message["allowed_mentions"]  # A preview notifies nobody.
        return message

    # -------------------------------------------------------------- dashboard

    @operation
    async def overview(self) -> dict:
        config = await self.settings.all()
        guild = self.guild
        return {
            "connected": guild is not None,
            "styles": {kind: self._style(config, kind) for kind in ("welcome", "goodbye")},
            "on": {kind: self._posts(config, kind) for kind in ("welcome", "goodbye")},
            "waiting": await self.store.waiting(),
            "problems": self._problems(guild, config) if guild else [],
            "failure": self.failure,
        }

    @operation
    async def save_design(self, kind: str, raw) -> dict:
        return await self.cards.save(kind, raw)

    @operation
    async def preview_design(
        self, kind: str, raw, member_id: str, sample: str, name: str
    ) -> tuple[bytes, str, str]:
        """The picture, the characters it leaves out, and the text that is posted above it."""
        member = None
        if member_id:
            known = self.guild.get_member(int(member_id)) if self.guild and member_id.isdecimal() else None
            if known is None:
                raise WelcomeError("That member is no longer here. Choose somebody else.", 404)
            member = known
        picture, left_out, values = await self.cards.preview(raw, self.guild, member, sample, name.strip())
        template = (await self.settings.all())[f"{kind}_message"]
        text = fill_in(template, {**values, "mention": f"@{values['name']}"})
        return picture, left_out, text.strip()[:MAX_LENGTH]

    def find_members(self, search: str) -> list[discord.Member]:
        if self.guild is None:
            raise WelcomeError("The bot is still connecting to Discord. Try again in a moment.", 503)
        wanted = search.casefold()
        found = [
            member for member in self.guild.members
            if not member.bot and (wanted in member.display_name.casefold() or wanted in member.name.casefold())
        ]
        return sorted(found, key=lambda member: member.display_name.casefold())

    @operation
    async def add_background(self, name: str, data: bytes) -> str:
        return await self.cards.add_background(name, data)

    @operation
    async def remove_background(self, background: str):
        await self.cards.remove_background(background)
