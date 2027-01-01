"""The trap channel and the limits for staff. Events, commands, buttons and the page all end up here."""

import asyncio
import json
import time
import weakref
from collections import Counter, deque
from datetime import timedelta

import discord

from .errors import GuardError
from .messages import ACTS, alert, buttons, notice, plain, summary
from .powers import Grip, give_back, names_of
from .raid import RaidMode
from .store import Store

NOTICE, TRUSTED = "notice", "trusted"
MAX_TRUSTED = 50
MAX_RECENT = 20_000         # Messages whose IDs are remembered, so that they can be deleted.
AFTERMATH = 120             # Seconds in which a caught account's messages are still deleted.
LONGEST = timedelta(days=27, hours=23)      # Discord allows 28 days.
MAX_ITEMS = 50
MAX_EXCERPT = 300
PAGE = 20
WRITING = (discord.MessageType.default, discord.MessageType.reply)
NEEDED = (("view_channel", "View Channel"), ("send_messages", "Send Messages"), ("embed_links", "Embed Links"))
MEASURES = {"timeout": "timed out", "softban": "removed from the server", "ban": "banned"}


class GuardService:
    def __init__(self, plugin):
        self.bot, self.log, self.settings = plugin.bot, plugin.log, plugin.settings
        self.store = Store(plugin.ctx.db)
        self.trusted: set[int] = set()
        self.stopping = False
        self.settle = 2.0           # Seconds in which more actions are collected before the alert is updated.
        self._recent: deque = deque(maxlen=MAX_RECENT)  # When, author, channel and ID.
        self._caught: dict[int, float] = {}
        self._acts: dict[int, deque] = {}
        self._cases: dict[int, dict] = {}   # What an account that was stopped just now has done.
        self._updates: dict[int, asyncio.Task] = {}
        self._locks = weakref.WeakValueDictionary()
        self.closing = asyncio.Event()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self.raid = RaidMode(self)

    async def start(self):
        await self.store.migrate()
        try:
            saved = json.loads(await self.settings.get(TRUSTED) or "[]")
            self.trusted = {int(user_id) for user_id in saved}
        except (ValueError, TypeError):
            self.log.warning("The list of trusted accounts could not be read, so nobody is trusted.")
        await self.raid.start()

    async def stop(self, patience: float = 8.0):
        self.stopping = True
        self.closing.set()
        self.raid.cancel()
        try:
            await asyncio.wait_for(self._idle.wait(), patience)
        except TimeoutError:
            self.log.warning("Stopped while an account was still being dealt with.")

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise GuardError("The plugin is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    def _lock(self, user_id: int) -> asyncio.Lock:
        """One thing at a time for each account."""
        lock = self._locks.get(user_id)
        if lock is None:
            lock = self._locks[user_id] = asyncio.Lock()
        return lock

    # ------------------------------------------------------------------ state

    @property
    def guild(self) -> discord.Guild | None:
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        # Without its own member, the server is unavailable.
        return guild if guild is not None and guild.me is not None else None

    def require_guild(self) -> discord.Guild:
        if self.guild is None:
            raise GuardError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    async def config(self) -> dict:
        """The settings, with numbers brought back into range."""
        values = await self.settings.all()
        for setting in self.settings.schema:
            if setting.max is not None:
                values[setting.key] = max(setting.min, min(values[setting.key], setting.max))
        if values["trap_action"] not in MEASURES:
            values["trap_action"] = "timeout"
        if values["raid_start"] not in ("auto", "alert", "off"):
            values["raid_start"] = "auto"
        return values

    def _ignored(self, guild, user_id: int) -> bool:
        return user_id in self.trusted or user_id == guild.me.id

    @staticmethod
    def _unfit(guild, channel_id: int, config: dict) -> str:
        """Why this channel must not be the trap, or nothing."""
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return "The trap channel no longer exists or is not a text channel. Choose another one."
        if channel_id == config["log_channel_id"]:
            return "The trap channel and the channel for alerts must not be the same."
        for name in ("system_channel", "rules_channel", "public_updates_channel"):
            if getattr(getattr(guild, name, None), "id", None) == channel_id:
                return f"#{channel.name} is used by Discord itself, for its own messages or the rules. " \
                       "Choose another trap channel."
        return ""

    # ----------------------------------------------------------- trap channel

    async def wrote(self, message: discord.Message):
        guild, author = self.guild, message.author
        if guild is None or message.guild is None or message.guild.id != guild.id or author.bot or message.webhook_id:
            return
        self._recent.append((time.monotonic(), author.id, message.channel.id, message.id))
        if message.type not in WRITING:
            return
        if self._caught.get(author.id, 0) > time.monotonic():
            # It was on its way already when the account was stopped.
            await self.clean(guild, author.id, 1)
            return
        config = await self.config()
        trap, channel = config["trap_channel_id"], message.channel
        if not trap or trap not in (channel.id, getattr(channel, "parent_id", None)):
            return
        if author.id == guild.owner_id or self._ignored(guild, author.id) or self._unfit(guild, trap, config):
            return
        # Without waiting for anything first, so that two messages do not catch the same account twice.
        now = time.monotonic()
        if self._caught.get(author.id, 0) > now:
            return
        self._caught = {user_id: until for user_id, until in self._caught.items() if until > now}
        self._caught[author.id] = now + AFTERMATH
        async with self._lock(author.id):
            await self._catch(guild, guild.get_member(author.id) or author, message, config)

    async def _catch(self, guild, member, message, config: dict):
        grip = Grip(member) if getattr(member, "guild", None) else None
        measure = "pause" if grip and grip.any else config["trap_action"]
        details = {"text": (message.content or "")[:MAX_EXCERPT]}
        number = await self.store.add("trap", member.id, str(getattr(member, "name", member.display_name)), False,
                                      details)
        reason, length = "Server Guard: wrote in the trap channel", timedelta(days=config["trap_days"])
        minutes = config["cleanup_minutes"]
        if measure == "pause":
            result = await self._pause(number, grip, reason)
        elif measure == "timeout":
            result = await self._timeout(member, length, reason)
        else:
            # Afterwards the bot could not write to them any more.
            await self._tell(member, guild, config)
            result = await self._remove(guild, member, measure, minutes * 60, reason)
        await self.store.change(number, **result)
        if not (result["measure"] in ("softban", "ban") and minutes):
            # After a ban, Discord deletes the messages itself.
            details["deleted"], missed = await self.clean(guild, member.id, minutes * 60, message)
            if missed:
                result["problem"] = " ".join(filter(None, (
                    result["problem"], f"Messages in {', '.join(missed)} could not be deleted. The bot needs Manage "
                                       "Messages there.")))
            await self.store.change(number, details=details, problem=result["problem"])
        if result["measure"] == "timeout":
            await self._tell(member, guild, config)
        await self._report(number, config, loud=measure == "pause")

    async def _tell(self, member, guild, config: dict):
        text = config["trap_message"].strip().replace("{server}", guild.name)[:2000]
        if text:
            try:
                await asyncio.wait_for(member.send(text, allowed_mentions=discord.AllowedMentions.none()), 5)
            except (discord.HTTPException, TimeoutError):
                pass    # Many people do not accept direct messages.

    async def _pause(self, number: int, grip: Grip, reason: str, before: dict | None = None) -> dict:
        """Take the staff roles away, and time the account out as well if it is not a bot."""
        saved = before or {}
        # Written down first, so that nothing is lost if the bot stops in between.
        planned = self._joined(saved, grip.plan())
        await self.store.change(number, saved=planned, measure="pause" if planned else "none")
        taken, problems = await grip.take(reason)
        saved, until = self._joined(saved, taken), 0
        if not grip.member.bot and not grip.stuck and not grip.owner:
            result = await self._timeout(grip.member, LONGEST, reason)
            saved, until = self._joined(saved, result["saved"]), result["ends_at"]
            problems += [result["problem"]] if result["problem"] else []
        return {"measure": "pause" if saved else "none", "saved": saved, "ends_at": until,
                "problem": " ".join(problems)}

    @staticmethod
    def _joined(old: dict, new: dict) -> dict:
        joined = {**old, **new}
        if roles := dict.fromkeys([*old.get("roles", []), *new.get("roles", [])]):
            joined["roles"] = list(roles)
        if "permissions" in joined:
            joined["permissions"] = {**new.get("permissions", {}), **old.get("permissions", {})}
        return joined

    @staticmethod
    async def _timeout(member, length: timedelta, reason: str) -> dict:
        done = {"measure": "timeout", "saved": {"timeout": True}, "ends_at": int(time.time() + length.total_seconds()),
                "problem": ""}
        try:
            await member.timeout(min(length, LONGEST), reason=reason)
        except discord.Forbidden:
            return {"measure": "none", "saved": {}, "ends_at": 0, "problem":
                    "The account could not be timed out. The bot needs Timeout Members, and its own role must be "
                    "above theirs."}
        except discord.HTTPException:
            return {"measure": "none", "saved": {}, "ends_at": 0,
                    "problem": "Discord did not time the account out. Do it by hand."}
        return done

    @staticmethod
    async def _remove(guild, member, measure: str, seconds: int, reason: str) -> dict:
        result = {"measure": "none", "saved": {}, "ends_at": 0, "problem": ""}
        try:
            await guild.ban(member, reason=reason, delete_message_seconds=seconds)
        except discord.HTTPException:
            return {**result, "problem": "The account could not be removed. The bot needs Ban Members, and its own "
                                         "role must be above theirs."}
        if measure == "softban":
            try:
                await guild.unban(discord.Object(member.id), reason=reason)
                return {**result, "measure": "softban"}
            except discord.HTTPException:
                result["problem"] = "The ban could not be taken back, so the account is still banned."
        return {**result, "measure": "ban", "saved": {"ban": True}}

    async def clean(self, guild, user_id: int, seconds: int, message=None) -> tuple[int, list[str]]:
        """Delete what an account wrote lately, in every channel. Returns how much, and where it failed."""
        oldest, found = time.monotonic() - seconds, {}
        kept = [entry for entry in self._recent if entry[1] != user_id]
        for when, author, channel_id, message_id in self._recent:
            if author == user_id and (when >= oldest or (message and message_id == message.id)):
                found.setdefault(channel_id, []).append(discord.Object(message_id))
        self._recent = deque(kept, maxlen=MAX_RECENT)
        deleted, missed = 0, []

        async def clean(channel_id: int, messages: list):
            nonlocal deleted
            channel = guild.get_channel(channel_id) or guild.get_thread(channel_id)
            if channel is None:
                return
            try:
                for start in range(0, len(messages), 100):
                    batch = messages[start:start + 100]
                    await channel.delete_messages(batch, reason="Server Guard: hacked account")
                    deleted += len(batch)
            except discord.NotFound:
                pass    # Somebody else was faster, such as another filter.
            except discord.HTTPException:
                missed.append(f"#{channel.name}")

        await asyncio.gather(*(clean(channel_id, messages) for channel_id, messages in found.items()))
        return deleted, missed

    async def place_notice(self) -> str:
        """Put the warning into the trap channel, and take it out of the previous one. Returns the channel's name."""
        guild, config = self.require_guild(), await self.config()
        trap = config["trap_channel_id"]
        problem = self._unfit(guild, trap, config) if trap else ""
        if trap and not problem and await self.notice_posted():
            return guild.get_channel(trap).name
        await self.remove_notice()
        if problem:
            raise GuardError(problem, 409)
        if not trap:
            return ""
        channel = guild.get_channel(trap)
        try:
            posted = await channel.send(embed=notice(), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            raise GuardError(f"The warning could not be posted in #{channel.name}. The bot needs View Channel, Send "
                             "Messages and Embed Links there.", 409) from None
        await self.settings.set(NOTICE, f"{channel.id}:{posted.id}")
        return channel.name

    async def notice(self) -> tuple[int, int]:
        channel_id, _, message_id = (await self.settings.get(NOTICE)).partition(":")
        return (int(channel_id), int(message_id)) if channel_id.isdigit() and message_id.isdigit() else (0, 0)

    async def notice_posted(self) -> bool:
        channel_id, message_id = await self.notice()
        if not message_id or channel_id != await self.settings.get("trap_channel_id"):
            return False
        channel = self.require_guild().get_channel(channel_id)
        if channel is None:
            return False
        try:
            await channel.fetch_message(message_id)
        except discord.NotFound:
            return False
        except discord.HTTPException:
            pass    # Discord does not say, so it is taken to be there.
        return True

    async def remove_notice(self):
        channel_id, message_id = await self.notice()
        channel = self.guild.get_channel(channel_id) if self.guild and message_id else None
        if channel is not None:
            try:
                await channel.get_partial_message(message_id).delete()
            except discord.HTTPException:
                pass
        await self.settings.set(NOTICE, "")

    # ------------------------------------------------------------------ staff

    async def acted(self, user_id: int | None, kind: str, label: str = "", amount: int = 1):
        """Somebody did one of the things that are counted."""
        guild = self.guild
        if guild is None or not user_id or self._ignored(guild, user_id):
            return
        config = await self.config()
        if self._ignored(guild, user_id):
            return      # Trusted in the meantime.
        # Nothing waits from here on, so that no action is counted for two cases.
        now, limit = time.monotonic(), config[f"max_{kind}"]
        window = config["window_minutes"] * 60
        history = self._acts.setdefault(user_id, deque())
        while history and history[0][0] < now - window:
            history.popleft()
        case = self._cases.get(user_id)
        if case and now > case["until"]:
            del self._cases[user_id]
            case = None
        history.append((now, kind, label, amount))
        if case:
            self._note(case, [(now, kind, label, amount)])
        if not limit or sum(entry[3] for entry in history if entry[1] == kind) < limit:
            if case:
                self._update_soon(user_id, case, config)
            return
        if not case:
            case = self._cases[user_id] = {"number": 0, "counts": Counter(), "items": [], "until": now + window}
            self._note(case, history)
        history.clear()
        async with self._lock(user_id):
            await self._stop_account(guild, user_id, case, config)

    @staticmethod
    def _note(case: dict, entries):
        for _, kind, label, amount in entries:
            case["counts"][kind] += amount
            if label and len(case["items"]) < MAX_ITEMS:
                case["items"].append(label[:100])

    @staticmethod
    def _details(case: dict) -> dict:
        return {"counts": dict(case["counts"]), "items": list(case["items"])}

    async def _stop_account(self, guild, user_id: int, case: dict, config: dict):
        member = await self._member(guild, user_id)
        known = member or self.bot.get_user(user_id)
        new = not case["number"]
        if new:
            name = str(getattr(known, "name", None) or getattr(known, "display_name", None) or user_id)
            case["number"] = await self.store.add(
                "staff", user_id, name, bool(getattr(known, "bot", False)), self._details(case))
        number = case["number"]
        before = await self.store.get(number)
        if before is None:
            return
        result = {}
        if member is None:
            result["problem"] = "The account is not on the server any more."
        elif config["staff_action"] == "pause":
            grip = Grip(member)
            if grip.owner:
                result["problem"] = f"{grip.obstacle()} If this was not you, change your password now."
            elif grip.any or (new and not member.bot):
                result = await self._pause(number, grip, f"Server Guard: {summary(case['counts'])}"[:500],
                                           before["saved"])
            elif new:
                result["problem"] = "This bot has no staff role that could be taken away. Kick it if it is not yours."
            extra = names_of(guild.default_role.permissions)
            if extra and member.bot:    # A person is timed out, which also covers this.
                result["problem"] = " ".join(filter(None, (
                    result.get("problem") or before["problem"],
                    f"@everyone has {', '.join(extra)}, so this bot can still use that. Take it from @everyone.")))
        await self.store.change(number, details=self._details(case), **result)
        await self._report(number, config, loud=new)

    async def _member(self, guild, user_id: int):
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.HTTPException:
                return None
        return member

    def _update_soon(self, user_id: int, case: dict, config: dict):
        """Many more actions may be on their way. They go into the alert together."""
        task = self._updates.get(user_id)
        if self.stopping or (task and not task.done()):
            return

        async def update():
            try:
                await asyncio.wait_for(self.closing.wait(), self.settle)
            except TimeoutError:
                pass
            # From here on, another action needs another update.
            self._updates.pop(user_id, None)
            async with self._lock(user_id):
                if case["number"]:
                    await self.store.change(case["number"], details=self._details(case))
                    await self._report(case["number"], config)

        self._updates[user_id] = asyncio.create_task(self._quietly(self.busy(update())))

    async def _quietly(self, work):
        try:
            await work
        except GuardError:
            pass
        except Exception:
            self.log.exception("An alert could not be updated.")

    # ----------------------------------------------------------------- alerts

    async def _report(self, number: int, config: dict, loud: bool = False):
        """Post the alert, or bring the one that is there up to date."""
        guild, incident = self.guild, await self.store.get(number)
        if guild is None or incident is None:
            return
        embed = alert(incident)
        place = await self.post_alert(incident["channel_id"], incident["message_id"], embed, buttons(incident), loud)
        if place:
            await self.store.change(number, channel_id=place[0], message_id=place[1])
        if loud and not incident["message_id"] and config["tell_owner"]:
            await self._tell_owner(guild, embed)

    async def post_alert(self, channel_id: int, message_id: int, embed, view, loud: bool) -> tuple[int, int] | None:
        """Returns where a new alert is."""
        guild, config = self.guild, await self.config()
        if guild is None:
            return None
        if message_id:
            channel = guild.get_channel(channel_id)
            if channel is not None:
                try:
                    await channel.get_partial_message(message_id).edit(embed=embed, view=view)
                except discord.HTTPException:
                    pass    # The page shows it as well.
            return None
        channel = guild.get_channel(config["log_channel_id"])
        if isinstance(channel, discord.TextChannel):
            role = guild.get_role(config["alert_role_id"]) if loud else None
            options = {"view": view} if view else {}
            mentions = discord.AllowedMentions(everyone=False, users=False, roles=[role] if role else False)
            try:
                posted = await channel.send(
                    role.mention if role else None, embed=embed, allowed_mentions=mentions, **options)
            except discord.HTTPException:
                self.log.warning("An alert could not be posted in the channel for alerts.")
            else:
                return channel.id, posted.id
        return None

    async def _tell_owner(self, guild, embed: discord.Embed):
        owner = guild.get_member(guild.owner_id) if guild.owner_id else None
        if owner is not None:
            try:
                await owner.send(f"This happened on **{plain(guild.name)}**:", embed=embed,
                                 allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                self.log.warning("The owner of the server does not accept direct messages from the bot.")

    # -------------------------------------------------------------- releasing

    async def release(self, number: int, who: str, user=None) -> dict:
        """Undo what was done to an account. `user` is who asks in Discord, and has to be allowed to."""
        guild, incident = self.require_guild(), await self.store.get(number)
        if incident is None:
            raise GuardError("That entry does not exist any more.", 404)
        if user is not None:
            self._may_release(user, incident)
        async with self._lock(incident["user_id"]):
            incident = await self.store.get(number)
            saved = incident["saved"]
            if incident["released_by"]:
                raise GuardError(f"{incident['released_by']} has released this account already.", 409)
            if not saved or self._over(incident):
                raise GuardError("There is nothing to take back any more.", 409)
            reason = f"Server Guard: released by {who}"[:500]
            notes = await self._undo(guild, incident, reason)
            await self.store.change(number, saved={}, released_by=who[:100], problem="", ends_at=0)
            for memory in (self._caught, self._acts, self._cases):
                memory.pop(incident["user_id"], None)
            await self._report(number, await self.config())
        return {"name": incident["user_name"], "notes": notes}

    @staticmethod
    def _may_release(user, incident: dict):
        rights = user.guild_permissions
        if user.id == incident["user_id"]:
            raise GuardError("Somebody else has to decide about your account.", 403)
        if incident["measure"] == "pause":
            if not rights.administrator:
                raise GuardError("Only administrators can give staff roles back.", 403)
        elif not (rights.ban_members if incident["measure"] == "ban" else rights.moderate_members):
            raise GuardError("You do not have the permission to do that.", 403)

    async def _undo(self, guild, incident: dict, reason: str) -> list[str]:
        saved, number = incident["saved"], incident["id"]
        if saved.get("ban"):
            try:
                await guild.unban(discord.Object(incident["user_id"]), reason=reason)
            except discord.NotFound:
                pass    # Somebody did it by hand.
            except discord.HTTPException:
                raise GuardError("The account could not be unbanned. The bot needs Ban Members.", 409) from None
            return ["They need a new invite to come back."]
        member = await self._member(guild, incident["user_id"])
        if member is None:
            if incident["measure"] == "pause":
                raise GuardError("The account is not on the server, so it cannot get its roles back.", 409)
            return ["The account is not on the server any more."]
        if saved.get("timeout"):
            try:
                await member.timeout(None, reason=reason)
            except discord.HTTPException:
                raise GuardError("The timeout could not be ended. The bot needs Timeout Members, and its own role "
                                 "must be above theirs.", 409) from None
        left, problems, gone = await give_back(member, saved, reason)
        if problems:
            await self.store.change(number, saved=left, problem=" ".join(problems), ends_at=0)
            raise GuardError(" ".join(problems), 409)
        return list(dict.fromkeys(gone))

    async def release_account(self, user_id: int, who: str, user) -> dict:
        """Everything that is in force against one account."""
        found = [incident for incident in await self.store.of(user_id)
                 if incident["saved"] and not self._over(incident)]
        if not found:
            raise GuardError("Nothing is in force against this account.", 404)
        for incident in found:
            self._may_release(user, incident)
        notes, name = [], ""
        for incident in found:
            result = await self.release(incident["id"], who, user)
            notes, name = notes + result["notes"], result["name"]
        return {"name": name, "notes": list(dict.fromkeys(notes))}

    # ------------------------------------------------------- what is shown

    @staticmethod
    def _over(incident: dict) -> bool:
        """A timeout that has run out. Roles do not come back by themselves."""
        return incident["measure"] == "timeout" and 0 < incident["ends_at"] <= time.time()

    async def problems(self) -> list[str]:
        guild = self.guild
        if guild is None:
            return []
        config, mine, found = await self.config(), guild.me.guild_permissions, []
        channel = guild.get_channel(config["log_channel_id"])
        if not isinstance(channel, discord.TextChannel):
            found.append("No channel for alerts is chosen, so nobody on your team hears about what happens.")
        else:
            here = channel.permissions_for(guild.me)
            if missing := [name for key, name in NEEDED if not getattr(here, key)]:
                found.append(f"The bot needs {', '.join(missing)} in #{channel.name}.")
            if channel.permissions_for(guild.default_role).view_channel:
                found.append(f"Everybody can see the alerts in #{channel.name}.")
        if trap := config["trap_channel_id"]:
            if problem := self._unfit(guild, trap, config):
                found.append(problem)
            elif not guild.get_channel(trap).permissions_for(guild.me).view_channel:
                found.append("The bot cannot see the trap channel.")
            elif not await self.notice_posted():
                found.append("There is no warning in the trap channel, so members do not know that they must not write "
                             "there.")
            key, name = (("moderate_members", "Timeout Members") if config["trap_action"] == "timeout"
                         else ("ban_members", "Ban Members"))
            if not getattr(mine, key):
                found.append(f"The bot needs {name} for the trap channel.")
            if not mine.manage_messages:
                found.append("The bot needs Manage Messages to delete what a caught account wrote.")
        if any(config[f"max_{kind}"] for kind in ACTS):
            if not mine.view_audit_log:
                found.append("The bot needs View Audit Log. Without it, it does not see what staff do.")
            if config["staff_action"] == "pause":
                if not mine.manage_roles:
                    found.append("The bot needs Manage Roles to stop a staff account.")
                if not mine.moderate_members and config["trap_action"] != "timeout":
                    found.append("The bot needs Timeout Members to time a staff account out.")
                blocked = [entry for entry in self._staff(guild) if entry["blocked"] and not entry["owner"]]
                if blocked and mine.manage_roles:
                    found.append(f"{len(blocked)} {'account' if len(blocked) == 1 else 'accounts'} with staff "
                                 "permissions cannot be stopped. Accounts shows which ones and why.")
        if any(config[f"max_{kind}"] for kind in ACTS) or trap:
            if extra := names_of(guild.default_role.permissions):
                found.append(f"@everyone has {', '.join(extra)}, so every hacked account can use that. Take it away.")
        if config["raid_start"] == "auto":
            if config["raid_invites"] and not mine.manage_guild:
                found.append("The bot needs Manage Server to pause invites in raid mode.")
            if config["raid_slowmode"] and not mine.manage_channels:
                found.append("The bot needs Manage Channels to slow the chat down in raid mode.")
        return found

    async def overview(self) -> dict:
        guild, config = self.guild, await self.config()
        channel = guild.get_channel(config["trap_channel_id"]) if guild and config["trap_channel_id"] else None
        return {
            "connected": guild is not None,
            "problems": await self.problems(),
            "trap": {
                "channel": channel.name if channel else "", "on": bool(config["trap_channel_id"]),
                "posted": await self.notice_posted() if channel else False,
                "action": MEASURES[config["trap_action"]], "days": config["trap_days"],
            },
            "staff": {
                "stops": config["staff_action"] == "pause", "minutes": config["window_minutes"],
                "limits": [{"name": name[1], "limit": config[f"max_{kind}"]} for kind, name in ACTS.items()],
            },
            "totals": await self.store.totals(),
        }

    async def incidents(self, kind: str, before: int) -> dict:
        if kind not in ("all", "trap", "staff"):
            raise GuardError("'kind' must be all, trap or staff.")
        found = await self.store.page(kind, before, PAGE + 1)
        return {"incidents": [self._describe(incident) for incident in found[:PAGE]], "more": len(found) > PAGE}

    def _describe(self, incident: dict) -> dict:
        details = incident["details"]
        over = self._over(incident)
        state = "released" if incident["released_by"] else "over" if over else incident["measure"]
        return {
            **{key: incident[key] for key in ("id", "kind", "user_name", "is_bot", "created_at", "ends_at", "problem",
                                              "released_by")},
            "user_id": str(incident["user_id"]), "state": state,
            "can_release": bool(incident["saved"]) and not over,
            "what": summary(details.get("counts", {})), "items": details.get("items", []),
            "text": details.get("text", ""), "deleted": details.get("deleted", 0),
        }

    def _staff(self, guild) -> list[dict]:
        found = []
        for member in guild.members:
            if member.id == guild.me.id:
                continue
            grip, owner = Grip(member), member.id == guild.owner_id
            if not (grip.any or owner or member.id in self.trusted):
                continue
            value = 0
            for role in (*grip.roles, *grip.own, *grip.stuck):
                value |= role.permissions.value
            found.append({
                "id": str(member.id), "name": member.display_name, "user_name": str(getattr(member, "name", "")),
                "bot": bool(member.bot), "owner": owner, "powers": names_of(discord.Permissions(value)),
                "trusted": member.id in self.trusted, "blocked": grip.obstacle(), "here": True,
            })
        return sorted(found, key=lambda entry: (not entry["owner"], entry["bot"], entry["name"].casefold()))

    async def accounts(self) -> dict:
        """Everybody whose actions are limited, or would be."""
        guild = self.guild
        if guild is None:
            return {"connected": False, "accounts": []}
        found = self._staff(guild)
        shown = {entry["id"] for entry in found}
        found += [{"id": str(user_id), "name": "", "user_name": "", "bot": False, "owner": False, "powers": [],
                   "trusted": True, "blocked": "", "here": False}
                  for user_id in sorted(self.trusted) if str(user_id) not in shown]
        return {"connected": True, "accounts": found}

    async def trust(self, user_id: int, trusted: bool):
        guild = self.require_guild()
        if trusted and user_id not in self.trusted:
            if guild.get_member(user_id) is None:
                raise GuardError("That account is not on the server.", 404)
            if len(self.trusted) >= MAX_TRUSTED:
                raise GuardError(f"There can be {MAX_TRUSTED} trusted accounts.", 409)
        changed = self.trusted | {user_id} if trusted else self.trusted - {user_id}
        # Before anything is awaited, so that two changes at once do not undo each other.
        self.trusted = changed
        await self.settings.set(TRUSTED, json.dumps(sorted(changed)))

    async def status(self) -> str:
        """For the command."""
        guild, config = self.require_guild(), await self.config()
        lines, totals = [], await self.store.totals()
        if trap := config["trap_channel_id"]:
            length = f" for {config['trap_days']} days" if config["trap_action"] == "timeout" else ""
            lines.append(f"🪤 Whoever writes in <#{trap}> is {MEASURES[config['trap_action']]}{length}.")
        else:
            lines.append("🪤 There is no trap channel.")
        limits = [f"{config[f'max_{kind}']} {name[1]}" for kind, name in ACTS.items() if config[f"max_{kind}"]]
        if limits:
            what = "is stopped" if config["staff_action"] == "pause" else "is reported"
            lines.append(f"🚨 A staff account {what} at {', '.join(limits)} within {config['window_minutes']} minutes.")
        else:
            lines.append("🚨 Staff accounts have no limits.")
        if raid := self.raid.current:
            lines.append(f"🚧 Raid mode is on until <t:{raid['until_at']}:t>." if raid["state"] == "on"
                         else "🚧 Many members are joining right now. Raid mode is off.")
        elif config["raid_start"] != "off":
            lines.append(f"🚧 {'Raid mode starts' if config['raid_start'] == 'auto' else 'An alert is sent'} when "
                         f"{config['raid_joins']} members join within {config['raid_seconds']} seconds.")
        else:
            lines.append("🚧 Raid mode only starts by hand.")
        lines.append(f"Caught in the trap: {totals['trap']}. Staff accounts noticed: {totals['staff']}. "
                     f"In force now: {totals['held']}.")
        problems = [f"⚠️ {plain(problem, 300)}" for problem in await self.problems()]
        lines += problems or ["✅ Everything is set up properly."]
        text = f"**Server Guard on {plain(guild.name)}**"
        for line in lines:
            if len(text) + len(line) > 1900:
                break
            text += f"\n{line}"
        return text
