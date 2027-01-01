"""Runs the giveaways. Buttons, commands, the page and the clock all end up here."""

import asyncio
import contextlib
import time
from dataclasses import dataclass
from secrets import SystemRandom

import discord

from .errors import GiveawayError
from .messages import DEFAULT_MESSAGE, button, card, notify, result
from .neighbours import PLUGINS, Neighbours
from .rules import DAY, Facts, many, unmet
from .spec import LIMITS, MENTIONS, check, check_end
from .store import Store

VERIFIER_ID = "verifier"
TICK = 20                # The longest wait before looking at the clock again.
RETRY = 5 * 60
REDRAW = 10              # Seconds between two updates of the same message, however many members enter.
CLEAN = 3600
MAX_OPEN = 50
PAGE = 50
CONNECTING = "The bot is still connecting to Discord. Try again in a moment."
UNKNOWN = "Something went wrong. The details are in the bot's log."


@dataclass(frozen=True)
class Config:
    win_message: str
    dm: bool
    who: str
    need_role_id: int
    keep: int


class GiveawayService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.neighbours = Neighbours(plugin.bot, plugin.log)
        self.stopping = False
        self._tell_at: dict[int, float] = {}       # When to try again after Discord refused.
        self._redraw_at: dict[int, float] = {}
        self._clean_at = 0.0
        self._posted: set[int] = set()             # Messages that matter when they are deleted.
        self._lock = asyncio.Lock()                # Held while a giveaway is posted, changed or drawn.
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
        self._task = asyncio.create_task(self._run(), name="giveaways-background")

    async def stop(self, patience: float = 8.0):
        """Refuse new work and let running work finish before Doppler closes the database."""
        self.stopping = True
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while a giveaway was still being handled.")
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise GiveawayError("The plugin is restarting. Try again in a moment.", 503)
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
                    self.log.exception("Looking after the giveaways failed.")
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
            raise GiveawayError(CONNECTING, 503)
        return self.guild

    async def config(self) -> Config:
        values = await self.settings.all()
        return Config(
            win_message=values["win_message"].strip() or DEFAULT_MESSAGE, dm=values["dm"], who=values["who"],
            need_role_id=values["need_role_id"] if values["who"] == "role" else 0,
            keep=min(max(values["keep_days"], 1), 365) * DAY,
        )

    def hold_up(self, guild, config: Config) -> str | None:
        """Why nobody can enter at the moment, or None."""
        if config.who == "role":
            role = guild.get_role(config.need_role_id) if config.need_role_id else None
            if role is None:
                return "Choose the role members need in the settings. Until then, nobody can enter."
            if role.is_default():
                return "The role members need cannot be @everyone. Until you change it, nobody can enter."
        # Installed rather than running: reloading Verifier must not let
        # everybody who is still unverified in.
        elif config.who != "always" and VERIFIER_ID in self.bot.plugins.manifests:
            return ("Verifier is installed, so nobody can enter before you decide how to combine the two. In the "
                    "settings, set \"Who can enter\" to members with a role and choose Verifier's verified role.")
        return None

    @staticmethod
    def missing(channel) -> list[str]:
        permissions = channel.permissions_for(channel.guild.me)
        needed = (("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("embed_links", "Embed Links"))
        return [name for key, name in needed if not getattr(permissions, key)]

    def _channel(self, channel_id: int) -> discord.TextChannel:
        channel = self._connected().get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise GiveawayError("The channel is not a text channel or no longer exists.")
        if missing := self.missing(channel):
            raise GiveawayError(f"The bot needs {', '.join(missing)} in #{channel.name}.", 403)
        return channel

    async def _facts(self, spec: dict, config: Config, *, drawing: bool) -> Facts:
        guild = self._connected()
        return Facts(
            now=time.time(), need_role_id=config.need_role_id,
            levels=await self.neighbours.numbers("levels") if spec["level"] else None,
            invites=await self.neighbours.numbers("invites") if spec["invites"] else None,
            roles={role.id for role in guild.roles} if drawing else None,
        )

    async def get(self, giveaway_id: int) -> dict:
        if (giveaway := await self.store.get(giveaway_id)) is None:
            raise GiveawayError("That giveaway does not exist any more.", 404)
        return giveaway

    # --------------------------------------------------------------- entering

    async def enter(self, member, giveaway_id: int) -> str:
        """Returns what to tell the member, who can then also leave again."""
        giveaway, config, now = await self.get(giveaway_id), await self.config(), int(time.time())
        if giveaway["status"] == "new":
            raise GiveawayError("This giveaway is just starting. Try again in a moment.")
        if giveaway["status"] != "open" or giveaway["ends_at"] <= now:
            raise GiveawayError("This giveaway is over.")
        spec = giveaway["spec"]
        if await self.store.entered(giveaway_id, member.id):
            return f"You are already in the giveaway for **{spec['prize']}**. Good luck! 🍀"
        if hold_up := self.hold_up(self._connected(), config):
            self.log.warning("%s could not enter a giveaway. %s", member.id, hold_up)
            raise GiveawayError("Nobody can enter at the moment. Please tell the server's staff.")
        facts = await self._facts(spec, config, drawing=False)
        for kind, (_, _, name) in PLUGINS.items():
            if spec["level" if kind == "levels" else kind] and getattr(facts, kind) is None:
                raise GiveawayError(f"{name} is not running right now, so your entry cannot be checked. "
                                    "Try again later.", 503)
        if missing := unmet(member, spec, facts):
            raise GiveawayError("You cannot enter yet:\n" + "\n".join(f"• {line}" for line in missing), 403)
        if not await self.store.enter(giveaway_id, member.id, now):
            raise GiveawayError("This giveaway is over.")
        await self._count_changed(giveaway)
        return f"You are in the giveaway for **{spec['prize']}**. Good luck! 🍀"

    async def leave(self, user_id: int, giveaway_id: int) -> str:
        giveaway = await self.get(giveaway_id)
        if giveaway["status"] != "open" or giveaway["ends_at"] <= time.time():
            raise GiveawayError("This giveaway is over.")
        if not await self.store.entered(giveaway_id, user_id):
            raise GiveawayError("You are not in this giveaway.")
        await self.store.leave(giveaway_id, user_id)
        await self._count_changed(giveaway)
        return f"You left the giveaway for **{giveaway['spec']['prize']}**."

    async def _count_changed(self, giveaway: dict):
        await self.store.change(giveaway["id"], stale=True)
        if not giveaway["stale"]:
            self.wake()

    # ------------------------------------------------------------------ clock

    async def tick(self, now: float | None = None) -> float:
        """Do everything that is due. Returns how many seconds to wait before the next look."""
        fixed = now
        if self.guild is None:
            return TICK
        for found in await self.store.waiting():
            async with self._lock:
                if self.stopping:
                    break
                # It may have been changed or deleted while another one was handled.
                if giveaway := await self.store.get(found["id"]):
                    now = fixed or time.time()
                    if giveaway["status"] == "open" and giveaway["ends_at"] <= now:
                        await self._finish(giveaway)
                    await self._show(giveaway["id"], now)
        now = fixed or time.time()
        if now >= self._clean_at:
            self._clean_at = now + CLEAN
            async with self._lock:
                for giveaway_id in await self.store.old(int(now - (await self.config()).keep)):
                    await self._delete(giveaway_id)
        moments = [now + TICK]
        for giveaway in await self.store.waiting():
            if giveaway["status"] == "open":
                moments.append(giveaway["ends_at"])
            if giveaway["announce"]:
                moments.append(self._tell_at.get(giveaway["id"], now))
            if giveaway["stale"]:
                moments.append(self._redraw_at.get(giveaway["id"], now))
        return min(max(min(moments) - now, 0.5), TICK)

    async def _show(self, giveaway_id: int, now: float):
        """Bring Discord up to date, unless it refused or was updated a moment ago."""
        giveaway = await self.get(giveaway_id)
        if giveaway["announce"] and self._tell_at.get(giveaway_id, 0) <= now:
            await self._announce(giveaway, now)
        if giveaway["stale"] and self._redraw_at.get(giveaway_id, 0) <= now:
            await self._redraw(giveaway, now)

    async def _redraw(self, giveaway: dict, now: float):
        giveaway_id, channel = giveaway["id"], None
        self._redraw_at[giveaway_id] = now + REDRAW
        # Before asking Discord, so that an entry in the meantime is not overlooked.
        await self.store.change(giveaway_id, stale=False)
        if giveaway["message"]:
            channel_id, message_id = map(int, giveaway["message"].split())
            channel = self._connected().get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            await channel.get_partial_message(message_id).edit(
                embed=await self._card(giveaway), view=button(giveaway_id) if giveaway["status"] == "open" else None,
            )
        except discord.NotFound:
            await self._message_gone(giveaway["message"])
        except (discord.HTTPException, OSError, TimeoutError) as error:
            self.log.warning("The message of giveaway %s could not be updated: %s", giveaway_id, type(error).__name__)
            self._redraw_at[giveaway_id] = now + RETRY
            await self.store.change(giveaway_id, stale=True)

    async def _card(self, giveaway: dict) -> discord.Embed:
        return card(giveaway, await self.store.count(giveaway["id"]), await self._winners(giveaway["id"]))

    async def _winners(self, giveaway_id: int) -> list[int]:
        return [winner["user_id"] for winner in await self.store.winners(giveaway_id) if not winner["replaced"]]

    async def _message_gone(self, message: str):
        self._posted.discard(int(message.split()[1]))
        await self.store.message_gone(message)

    async def messages_deleted(self, channel_id: int, message_ids):
        for message_id in self._posted.intersection(message_ids):
            await self._message_gone(f"{channel_id} {message_id}")

    # ---------------------------------------------------------------- drawing

    async def _draw(self, giveaway: dict, number: int, without: set[int]) -> list[int]:
        """Up to `number` members who are still here and still meet the requirements."""
        guild, spec = self._connected(), giveaway["spec"]
        facts = await self._facts(spec, await self.config(), drawing=True)
        entries = [user_id for user_id in await self.store.entries(giveaway["id"]) if user_id not in without]
        SystemRandom().shuffle(entries)
        winners = []
        for user_id in entries:
            member = guild.get_member(user_id)
            if member is not None and not unmet(member, spec, facts):
                winners.append(user_id)
                if len(winners) == number:
                    break
        return winners

    async def _finish(self, giveaway: dict):
        winners = await self._draw(giveaway, giveaway["spec"]["winners"], set())
        # Stored before anything is posted, so that trouble with Discord cannot cause a second draw.
        await self.store.draw(giveaway["id"], winners, [], "end", closed_at=int(time.time()))
        self._redraw_at.pop(giveaway["id"], None)

    async def _announce(self, giveaway: dict, now: float):
        giveaway_id, kind = giveaway["id"], giveaway["announce"]
        config, guild = await self.config(), self._connected()
        winners = [winner["user_id"] for winner in await self.store.winners(giveaway_id)
                   if not winner["replaced"] and (kind == "end" or not winner["told"])]
        # Before sending, so that trouble with the database cannot make the bot post again and again.
        await self.store.change(giveaway_id, announce="", problem="")
        self._tell_at.pop(giveaway_id, None)
        message = result(giveaway, winners, config.win_message, guild.name, again=kind != "end",
                         entries=await self.store.count(giveaway_id))
        try:
            posted = await self._send(giveaway, message)
        except Exception as error:
            expected = isinstance(error, GiveawayError)
            problem = f"The winners are not announced yet. {error.message if expected else UNKNOWN}"
            if not expected:
                self.log.exception("The winners of giveaway %s could not be announced.", giveaway_id)
            elif problem != giveaway["problem"]:
                self.log.warning("Giveaway %s: %s", giveaway_id, problem)
            await self.store.change(giveaway_id, announce=kind, problem=problem)
            self._tell_at[giveaway_id] = now + RETRY
            return
        await self.store.told(giveaway_id)
        if config.dm:
            for user_id in winners:
                if member := guild.get_member(user_id):
                    # Many people do not accept messages from bots.
                    with contextlib.suppress(discord.HTTPException, OSError, TimeoutError):
                        await member.send(f"🎉 You won **{giveaway['spec']['prize']}** on {guild.name}! "
                                          f"{posted.jump_url}", allowed_mentions=discord.AllowedMentions.none())

    async def _send(self, giveaway: dict, message: dict):
        """Post in the giveaway's channel, as a reply to it where that is possible."""
        channel = self._channel(int(giveaway["spec"]["channel_id"]))
        if giveaway["message"] and channel.permissions_for(channel.guild.me).read_message_history:
            message["reference"] = discord.MessageReference(
                message_id=int(giveaway["message"].split()[1]), channel_id=channel.id, guild_id=channel.guild.id,
                fail_if_not_exists=False,
            )
        return await self._post(channel, **message)

    @staticmethod
    async def _post(channel, *, picture: bool = False, **message):
        try:
            return await channel.send(**message)
        except discord.Forbidden:
            raise GiveawayError(f"Discord does not let the bot post in #{channel.name}.", 403) from None
        except discord.HTTPException as error:
            hint = " Check the address of the picture." if error.status == 400 and picture else ""
            raise GiveawayError(f"Discord did not take the message (error {error.status}).{hint}", 502) from None
        except (OSError, TimeoutError):
            raise GiveawayError("Discord could not be reached.", 502) from None

    # --------------------------------------------------------------- changing

    def _check_choices(self, spec: dict, before: dict | None):
        """Roles and plugins must exist, unless the giveaway already had them."""
        guild, known = self._connected(), before or {"roles": [], "blocked": [], "mention": "none"}
        new = {*spec["roles"], *spec["blocked"]} - {*known["roles"], *known["blocked"]}
        if spec["mention"] not in MENTIONS and spec["mention"] != known["mention"]:
            new.add(spec["mention"])
        for role_id in new:
            if int(role_id) == guild.id or guild.get_role(int(role_id)) is None:
                raise GiveawayError("That role does not exist.")
        for kind, key in (("levels", "level"), ("invites", "invites")):
            if spec[key] and not known.get(key) and not self.neighbours.running(kind):
                raise GiveawayError(f"This needs the {PLUGINS[kind][2]} plugin, which is not running.")

    async def start_new(self, values, ends_at, host_id: int = 0) -> dict:
        spec, now = check(values), time.time()
        ends_at = check_end(ends_at, now)
        async with self._lock:
            if hold_up := self.hold_up(self._connected(), await self.config()):
                raise GiveawayError(hold_up)
            channel = self._channel(int(spec["channel_id"]))
            self._check_choices(spec, None)
            if await self.store.count_open() >= MAX_OPEN:
                raise GiveawayError(f"There can be at most {MAX_OPEN} giveaways at the same time.")
            giveaway_id = await self.store.add(spec, host_id, int(now), ends_at)
            try:
                await self._publish(await self.get(giveaway_id), channel, silent=False)
            except Exception:
                await self.store.delete(giveaway_id)
                raise
        self.wake()
        return {"id": str(giveaway_id), "prize": spec["prize"], "ends_at": ends_at, "channel": channel.name}

    async def _publish(self, giveaway: dict, channel, *, silent: bool):
        """Post the message with the button. `silent` notifies nobody."""
        spec = giveaway["spec"]
        told = notify({**spec, "mention": "none"} if silent else spec)
        posted = await self._post(channel, picture=bool(spec["image"]), embed=await self._card(giveaway),
                                  view=button(giveaway["id"]), **told)
        try:
            await self.store.change(giveaway["id"], status="open", message=f"{channel.id} {posted.id}", stale=False)
        except Exception:
            with contextlib.suppress(discord.HTTPException, OSError, TimeoutError):
                await posted.delete()
            raise
        self._posted.add(posted.id)

    def _open(self, giveaway: dict):
        if giveaway["status"] != "open" or giveaway["ends_at"] <= time.time():
            raise GiveawayError("This giveaway is already over.")

    async def save(self, giveaway_id: int, values, ends_at) -> dict:
        """Change a giveaway that is running. Entries stay, and are checked again in the draw."""
        spec = check(values)
        async with self._lock:
            giveaway = await self.get(giveaway_id)
            self._open(giveaway)
            if ends_at != giveaway["ends_at"]:
                ends_at = check_end(ends_at, time.time())
            if spec["channel_id"] != giveaway["spec"]["channel_id"]:
                if giveaway["message"] and self._channel_of(giveaway) is not None:
                    raise GiveawayError("A giveaway stays in its channel. Cancel it and start a new one instead.")
                self._channel(int(spec["channel_id"]))
            self._check_choices(spec, giveaway["spec"])
            await self.store.change(giveaway_id, spec=spec, ends_at=ends_at, stale=True)
            self._redraw_at.pop(giveaway_id, None)
            await self._show(giveaway_id, time.time())
        self.wake()
        return {"id": str(giveaway_id), "prize": spec["prize"], "ends_at": ends_at}

    async def post_again(self, giveaway_id: int) -> str:
        """After somebody deleted the message. Notifies nobody."""
        async with self._lock:
            giveaway = await self.get(giveaway_id)
            self._open(giveaway)
            if giveaway["message"] and self._channel_of(giveaway) is not None:
                raise GiveawayError("The giveaway's message is still there.")
            channel = self._channel(int(giveaway["spec"]["channel_id"]))
            await self._publish(giveaway, channel, silent=True)
        return channel.name

    async def _outcome(self, giveaway_id: int) -> dict:
        """Post a result right away, and tell how that went."""
        await self._show(giveaway_id, time.time())
        giveaway = await self.get(giveaway_id)
        return {"prize": giveaway["spec"]["prize"], "problem": giveaway["problem"] or None,
                "winners": [self._person(user_id) for user_id in await self._winners(giveaway_id)]}

    async def end(self, giveaway_id: int) -> dict:
        """Draw the winners now."""
        async with self._lock:
            giveaway = await self.get(giveaway_id)
            if giveaway["status"] != "open":
                raise GiveawayError("This giveaway is already over.")
            # First of all, so that nobody gets in during the draw.
            now = int(time.time())
            await self.store.change(giveaway_id, ends_at=min(giveaway["ends_at"], now))
            await self._finish(giveaway)
            return await self._outcome(giveaway_id)

    async def reroll(self, giveaway_id: int, user_id: int | None = None) -> dict:
        """Draw new winners, for one of them or for all. Nobody is drawn twice."""
        async with self._lock:
            giveaway = await self.get(giveaway_id)
            if giveaway["status"] != "ended":
                raise GiveawayError("New winners can only be drawn once a giveaway has ended.")
            drawn = await self.store.winners(giveaway_id)
            replaced = [winner["user_id"] for winner in drawn if not winner["replaced"]]
            if user_id is not None:
                if user_id not in replaced:
                    raise GiveawayError("That member is not one of the winners.")
                replaced = [user_id]
            number = len(replaced) or giveaway["spec"]["winners"]
            winners = await self._draw(giveaway, number, {winner["user_id"] for winner in drawn})
            if not winners:
                raise GiveawayError("Nobody else who entered can win, so nothing was changed.")
            if replaced and len(winners) < number:
                raise GiveawayError(f"Only {many(len(winners), 'other member')} can win, so nothing was changed. "
                                    "Replace the winners one at a time.")
            # A result that is still waiting to be posted simply names the new winners.
            await self.store.draw(giveaway_id, winners, replaced, giveaway["announce"] or "reroll")
            self._tell_at.pop(giveaway_id, None)
            self._redraw_at.pop(giveaway_id, None)
            return {**await self._outcome(giveaway_id), "new": [self._person(winner) for winner in winners]}

    async def cancel(self, giveaway_id: int) -> str:
        async with self._lock:
            giveaway = await self.get(giveaway_id)
            if giveaway["status"] != "open":
                raise GiveawayError("This giveaway is already over.")
            await self.store.change(giveaway_id, status="cancelled", closed_at=int(time.time()), stale=True)
            self._redraw_at.pop(giveaway_id, None)
            await self._show(giveaway_id, time.time())
        return giveaway["spec"]["prize"]

    async def delete(self, giveaway_id: int) -> str:
        """Forget a giveaway that is over. Its messages stay."""
        async with self._lock:
            giveaway = await self.get(giveaway_id)
            if giveaway["status"] == "open":
                raise GiveawayError("Cancel the giveaway before you delete it.")
            await self._delete(giveaway_id)
        return giveaway["spec"]["prize"]

    async def _delete(self, giveaway_id: int):
        if (giveaway := await self.store.get(giveaway_id)) and giveaway["message"]:
            self._posted.discard(int(giveaway["message"].split()[1]))
        await self.store.delete(giveaway_id)
        self._tell_at.pop(giveaway_id, None)
        self._redraw_at.pop(giveaway_id, None)

    # ---------------------------------------------------------------- reading

    def _channel_of(self, giveaway: dict):
        return self.guild.get_channel(int(giveaway["spec"]["channel_id"])) if self.guild else None

    def _person(self, user_id: int) -> dict:
        member = self.guild.get_member(user_id) if self.guild else None
        return {"id": str(user_id), "name": member.display_name if member else f"Member {user_id}",
                "present": member is not None}

    def _role_name(self, role_id) -> str:
        role = self.guild.get_role(int(role_id)) if self.guild else None
        return f"@{role.name}" if role else "a deleted role"

    @staticmethod
    def _usual(item) -> str:
        return str(item.id) if item is not None else ""

    async def options(self) -> dict:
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
                 "missing": self.missing(channel)}
                for category, channels in guild.by_category() for channel in channels
                if isinstance(channel, discord.TextChannel)
            ],
            "roles": [
                {"id": str(role.id), "name": role.name, "mentionable": role.mentionable or everyone}
                for role in sorted(guild.roles, reverse=True) if not role.is_default()
            ],
            "everyone": everyone, "levels": self.neighbours.running("levels"),
            "invites": self.neighbours.running("invites"),
        }

    def _trouble(self, giveaway: dict) -> str | None:
        """What is or will be in the way of this giveaway."""
        if giveaway["status"] != "open" or self.guild is None:
            return giveaway["problem"] or None
        spec = giveaway["spec"]
        try:
            self._channel(int(spec["channel_id"]))
        except GiveawayError as error:
            return error.message
        if not giveaway["message"]:
            return "The message was deleted in Discord, so nobody can enter. Post it again, or cancel the giveaway."
        if any(self.guild.get_role(int(role)) is None for role in spec["roles"]):
            return "A role that members need no longer exists."
        for kind, key in (("levels", "level"), ("invites", "invites")):
            if spec[key] and not self.neighbours.running(kind):
                return f"{PLUGINS[kind][2]} is not running, so nobody can enter at the moment."
        return None

    async def overview(self) -> dict:
        guild, counts, now = self.guild, await self.store.counts(), int(time.time())
        giveaways = []
        for giveaway in await self.store.all():
            if giveaway["status"] == "new":
                continue
            channel = self._channel_of(giveaway)
            giveaways.append({
                **{key: giveaway[key] for key in ("spec", "status", "started_at", "ends_at", "closed_at")},
                "id": str(giveaway["id"]), "entries": counts.get(giveaway["id"], 0),
                "winners": [self._person(user_id) for user_id in await self._winners(giveaway["id"])],
                "host": self._person(giveaway["host_id"])["name"] if giveaway["host_id"] else "Dashboard",
                "channel": channel.name if channel else None,
                "posted": bool(giveaway["message"] and channel), "problem": self._trouble(giveaway),
            })
        return {
            "connected": guild is not None, "now": now, "giveaways": giveaways, "limits": {**LIMITS, "open": MAX_OPEN},
            "hold_up": self.hold_up(guild, await self.config()) if guild else None,
        }

    async def entrants(self, giveaway_id: int, offset: int) -> dict:
        """Who entered, and why somebody could not win."""
        giveaway, guild = await self.get(giveaway_id), self._connected()
        entries, winners = await self.store.entries(giveaway_id), await self.store.winners(giveaway_id)
        facts = await self._facts(giveaway["spec"], await self.config(), drawing=True)
        before = {winner["user_id"] for winner in winners if winner["replaced"]}
        found = []
        for user_id in entries[offset:offset + PAGE]:
            member = guild.get_member(user_id)
            reasons = unmet(member, giveaway["spec"], facts, self._role_name) if member else ["Left the server"]
            if user_id in before:
                reasons = ["Was drawn before and replaced"]
            found.append({**self._person(user_id), "problem": "; ".join(reasons) or None})
        return {"total": len(entries), "offset": offset, "size": PAGE, "entries": found}
