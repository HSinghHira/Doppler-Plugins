"""The rules behind the commands. Discord and the page share this."""

import asyncio
import json
import time
from dataclasses import dataclass

import discord

from . import locks
from .clearing import Clearing, Job
from .errors import CommandError
from .messages import NO_MENTIONS, compose, plain, values_for
from .registry import Registry
from .spec import (
    MAX_ADDRESS,
    MAX_DESCRIPTION,
    MAX_NAME,
    MAX_TEXT,
    MAX_TITLE,
    RESERVED,
    asks_for,
    check,
    shape,
)
from .store import Store

MAX_COMMANDS = 25


@dataclass(frozen=True)
class Tool:
    name: str
    summary: str
    who: str                            # What people need to use it.
    needs: tuple[str, ...] = ()         # What the bot needs.


TOOLS = (
    Tool("clear", "Deletes all messages in a channel, or only some of them", "Manage Messages",
         ("manage_messages", "read_message_history")),
    Tool("lock", "Stops members from writing in a channel", "Manage Channels", ("manage_roles",)),
    Tool("unlock", "Lets members write again, as before the lock", "Manage Channels", ("manage_roles",)),
    Tool("say", "Posts a message as the bot", "Manage Messages", ("send_messages",)),
    Tool("move-all", "Moves everybody from one voice channel to another", "Move Members",
         ("move_members", "connect")),
    Tool("avatar", "Shows a member's profile picture in full size", "Everyone"),
    Tool("roll", "Rolls dice, such as 2d6+1", "Everyone"),
    Tool("coin-flip", "Flips a coin", "Everyone"),
)


def title_of(permission: str) -> str:
    return permission.replace("_", " ").title()


class CommandService:
    def __init__(self, plugin):
        self.bot, self.settings, self.log = plugin.bot, plugin.settings, plugin.log
        self.store = Store(plugin.ctx.db)
        self.registry = Registry(self.bot, self.log)
        self.clearing = Clearing(self.log, self._cleared)
        self.tools: dict[str, discord.app_commands.Command] = {}
        self.views: set[discord.ui.View] = set()     # Still waiting for somebody to press a button.
        self.stopping = False
        self._commands: list[dict] = []
        self._off: set[str] = set()
        self._used_at: dict[tuple[int, int], float] = {}
        self._lock = asyncio.Lock()
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._opening: asyncio.Task | None = None
        self._log_problem = ""

    # -------------------------------------------------------------- lifecycle

    async def start(self):
        await self.store.migrate()
        self._commands = await self.store.commands()
        try:
            stored = json.loads(await self.settings.get("off"))
        except ValueError:
            stored = []
        self._off = {tool.name for tool in TOOLS if isinstance(stored, list) and tool.name in stored}

    def connect(self, cog, tools: dict, build):
        """The cog's commands, and how to make one from a spec."""
        self.registry.cog, self.registry.build, self.tools = cog, build, tools

    def begin(self):
        self.registry.begin()
        if self.bot.is_ready():
            self.open()   # Doppler tells Discord about the commands after a reload.
        else:
            self._opening = asyncio.create_task(self._open_late(), name="customcommands-open")

    def open(self):
        """Add the commands. By now, every other plugin had the chance to take its own."""
        if not self.registry.opened and not self.stopping:
            self._apply()

    async def _open_late(self):
        """In case on_connect was missed. Doppler has told Discord by then, so do it again."""
        await self.bot.wait_until_ready()
        if not self.registry.opened:
            self.open()
            self.registry.tell_discord()

    async def stop(self):
        """Refuse new work and let database work finish before Doppler closes the database."""
        self.stopping = True
        for view in list(self.views):
            view.stop()
        await self.registry.stop()
        if self._opening is not None:
            self._opening.cancel()
            await asyncio.gather(self._opening, return_exceptions=True)
        await self.clearing.shut_down()
        try:
            await asyncio.wait_for(self._idle.wait(), 5)
        except TimeoutError:
            self.log.warning("Stopped while a request was still running.")

    async def busy(self, work):
        """Run something that `stop()` waits for."""
        if self.stopping:
            work.close()
            raise CommandError("The plugin is restarting. Try again in a moment.", 503)
        self._running += 1
        self._idle.clear()
        try:
            return await work
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    def _apply(self) -> bool:
        tools = {name: command for name, command in self.tools.items() if name not in self._off}
        return self.registry.apply(tools, self._commands)

    def _update(self) -> bool:
        """After a change. Returns whether Discord is being told."""
        changed = self.registry.opened and self._apply()
        if changed or self.registry.problem:
            self.registry.tell_discord()
        return changed

    # ---------------------------------------------------------------- Discord

    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise CommandError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    @staticmethod
    def require(channel, *names: str):
        """Check what the bot may do in a channel."""
        permissions = channel.permissions_for(channel.guild.me)
        if missing := [title_of(name) for name in ("view_channel", *names) if not getattr(permissions, name)]:
            raise CommandError(f"The bot needs {', '.join(missing)} in {channel.mention}.", 403)

    async def note(self, title: str, actor, text: str):
        """Tell the log channel what somebody did with a command."""
        channel_id = await self.settings.get("log_channel_id")
        if not channel_id or self.guild is None:
            return
        channel = self.guild.get_channel(channel_id)
        embed = discord.Embed(title=title, description=text[:4096], colour=0x5865F2, timestamp=discord.utils.utcnow())
        embed.add_field(name="By", value=actor.mention)
        try:
            if not isinstance(channel, discord.TextChannel):
                raise CommandError("The log channel no longer exists.")
            self.require(channel, "send_messages", "embed_links")
            await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
            self._log_problem = ""
        except (CommandError, discord.HTTPException, OSError, TimeoutError) as error:
            reason = error.message if isinstance(error, CommandError) else "Discord did not take the message."
            if reason != self._log_problem:
                self.log.warning("Could not write to the log channel: %s", reason)
            self._log_problem = reason

    # --------------------------------------------------------- ready-made ones

    async def turn(self, name, on) -> bool:
        """Turn a ready-made command on or off."""
        if not isinstance(on, bool):
            raise CommandError("'on' must be true or false.")
        if not isinstance(name, str) or name not in self.tools:
            raise CommandError("That command does not exist.", 404)
        async with self._lock:
            if on and any(command["spec"]["name"] == name for command in self._commands):
                raise CommandError(f"You have a command of your own called /{name}. Rename or delete it first.", 409)
            off = self._off - {name} if on else self._off | {name}
            await self.settings.set("off", json.dumps(sorted(off)))
            self._off = off
            return self._update()

    def clear(self, job: Job):
        if self.stopping:
            raise CommandError("The plugin is restarting. Try again in a moment.", 503)
        self.require(job.channel, "read_message_history", "manage_messages")
        self.clearing.start(job)

    async def _cleared(self, job: Job):
        if job.deleted:
            await self.note("🧹 Channel cleared", job.actor, job.summary())

    async def lock(self, channel: discord.TextChannel, actor, reason: str | None) -> str:
        self.require(channel, "manage_roles")
        async with self._lock:
            before = await self.store.lock(channel.id)
            rules = locks.plan(channel)
            if not rules:
                raise CommandError(f"{channel.mention} is already locked." if before else
                                   f"Members cannot write in {channel.mention} anyway.")
            # Somebody may have opened it by hand since. Then what is left of the first lock is still undone.
            rules += [old for old in before or () if all(old["id"] != rule["id"] for rule in rules)]
            # Saved first, so that it can be undone whatever happens next.
            await self.store.save_lock(channel.id, rules)
            try:
                await locks.apply(channel, rules, f"{actor.name}: lock")
            except locks.Halfway:
                raise
            except Exception:
                await self.store.forget_lock(channel.id)
                raise
        text = f"🔒 This channel is locked.{f' Reason: {plain(reason)}' if reason else ''}"
        said = await self._announce(channel, text)
        await self.note("🔒 Channel locked", actor,
                        f"{channel.mention}{f' for this reason: {plain(reason)}' if reason else ''}")
        return f"✅ Members can no longer write in {channel.mention}. Use `/unlock` to undo this.{said}"

    async def unlock(self, channel: discord.TextChannel, actor) -> str:
        self.require(channel, "manage_roles")
        async with self._lock:
            rules = await self.store.lock(channel.id)
            if rules is None:
                raise CommandError(f"{channel.mention} was not locked with `/lock`, so there is nothing to undo.")
            await locks.undo(channel, rules, f"{actor.name}: unlock")
            await self.store.forget_lock(channel.id)
        said = await self._announce(channel, "🔓 This channel is open again.")
        await self.note("🔓 Channel unlocked", actor, channel.mention)
        return f"✅ {channel.mention} is as it was before the lock.{said}"

    async def _announce(self, channel, text: str) -> str:
        if not await self.settings.get("announce_locks"):
            return ""
        try:
            await channel.send(text, allowed_mentions=NO_MENTIONS)
        except (discord.HTTPException, OSError, TimeoutError):
            return " The bot could not post a message about it there."
        return ""

    async def say(self, channel, user, text: str) -> str:
        """Post as the bot, without letting anybody do more than they could do themselves."""
        self.require(channel, "send_messages_in_threads" if isinstance(channel, discord.Thread) else "send_messages")
        theirs = channel.permissions_for(user)
        may_write = theirs.send_messages_in_threads if isinstance(channel, discord.Thread) else theirs.send_messages
        if not (theirs.view_channel and may_write and theirs.manage_messages):
            raise CommandError(f"You need Send Messages and Manage Messages in {channel.mention} yourself.", 403)
        text = text.replace("\\n", "\n").strip()
        if not text:
            raise CommandError("Write a message first.")
        allowed = discord.AllowedMentions(
            users=True, everyone=theirs.mention_everyone,
            roles=[role for role in channel.guild.roles
                   if f"<@&{role.id}>" in text and (role.mentionable or theirs.mention_everyone)],
        )
        try:
            message = await channel.send(text, allowed_mentions=allowed)
        except (discord.HTTPException, OSError, TimeoutError):
            raise CommandError("Discord did not take the message. Try again in a moment.", 502) from None
        await self.note("📢 Message posted as the bot", user, f"{message.jump_url}\n{text}")
        return f"✅ Posted in {channel.mention}."

    async def move_all(self, origin, target, user) -> str:
        if origin.id == target.id:
            raise CommandError("Choose two different channels.")
        for channel in (origin, target):
            self.require(channel, "connect", "move_members")
            theirs = channel.permissions_for(user)
            if not (theirs.view_channel and theirs.connect and theirs.move_members):
                raise CommandError(f"You need Connect and Move Members in {channel.mention} yourself.", 403)
        people = list(origin.members)
        if not people:
            raise CommandError(f"Nobody is in {origin.mention}.")
        moved = 0
        for member in people:
            try:
                await member.move_to(target, reason=f"{user.name}: move-all")
                moved += 1
            except (discord.HTTPException, OSError, TimeoutError):
                continue   # They left in the meantime, or are somewhere else by now.
        if not moved:
            raise CommandError("Discord did not let the bot move anybody.", 502)
        who = "1 member" if moved == 1 else f"{moved} members"
        await self.note("🔀 Members moved", user, f"{who} from {origin.mention} to {target.mention}")
        rest = f" {len(people) - moved} could not be moved." if moved < len(people) else ""
        return f"✅ Moved {who} to {target.mention}.{rest}"

    # --------------------------------------------------------- their own ones

    def _get(self, command_id: int) -> dict:
        for command in self._commands:
            if command["id"] == command_id:
                return command
        raise CommandError("That command does not exist any more.", 404)

    def _check_name(self, name: str, command_id: int | None):
        if any(command["spec"]["name"] == name and command["id"] != command_id for command in self._commands):
            raise CommandError(f"You already have a command called /{name}.", 409)
        if name in self.tools and name not in self._off:
            raise CommandError(f"/{name} is one of the ready-made commands. Turn that off first.", 409)
        if name in RESERVED:
            raise CommandError(f"/{name} belongs to Doppler or one of its plugins. Choose another name.", 409)
        before = self._get(command_id)["spec"]["name"] if command_id is not None else None
        if name != before and name not in self.tools and self.bot.tree.get_command(name) is not None:
            raise CommandError(f"Another plugin has a command called /{name}. Choose another name.", 409)

    async def save(self, command_id: int | None, values) -> dict:
        spec = check(values)
        async with self._lock:
            before = self._get(command_id)["spec"] if command_id is not None else None
            if before is None and len(self._commands) >= MAX_COMMANDS:
                raise CommandError(f"There can be at most {MAX_COMMANDS} commands. Delete one first.")
            self._check_name(spec["name"], command_id)
            if spec["who"] == "role" and (before is None or before["role_id"] != spec["role_id"]):
                guild = self._connected()
                if int(spec["role_id"]) == guild.id or guild.get_role(int(spec["role_id"])) is None:
                    raise CommandError("That role does not exist.")
            if before is None:
                command_id = await self.store.add(spec)
            else:
                await self.store.change(command_id, spec)
            self._commands = await self.store.commands()
            self._update()
        return {"id": str(command_id), "name": spec["name"],
                "waits": before is None or shape(before) != shape(spec)}

    async def delete(self, command_id: int) -> str:
        async with self._lock:
            name = self._get(command_id)["spec"]["name"]
            await self.store.delete(command_id)
            self._commands = await self.store.commands()
            self._update()
        return name

    def commands(self) -> list[dict]:
        return self._commands

    async def answer(self, interaction: discord.Interaction, command_id: int, member=None, text: str | None = None):
        """Somebody used one of the server's own commands."""
        spec = self._get(command_id)["spec"]
        permissions = interaction.permissions
        staff = permissions.manage_messages or permissions.administrator
        if spec["who"] == "staff" and not staff:
            raise CommandError("You need the Manage Messages permission to do that.", 403)
        if spec["who"] == "role" and not permissions.administrator \
                and all(str(role.id) != spec["role_id"] for role in getattr(interaction.user, "roles", ())):
            raise CommandError(f"Only members with the role <@&{spec['role_id']}> can use this.", 403)
        if not spec["private"] and not staff:
            await self._wait_their_turn(command_id, interaction.user.id)
        await interaction.response.send_message(**compose(spec, values_for(interaction, member, text)))
        await self.store.used(command_id)
        # A change or deletion may have replaced the list in the meantime.
        for command in self._commands:
            if command["id"] == command_id:
                command["uses"] += 1

    async def _wait_their_turn(self, command_id: int, user_id: int):
        pause, now = min(max(await self.settings.get("cooldown"), 0), 3600), time.monotonic()
        left = self._used_at.get((command_id, user_id), now - pause) + pause - now
        if left > 0:
            raise CommandError(f"You can use this again <t:{int(time.time() + left) + 1}:R>.", 429)
        self._used_at = {key: at for key, at in self._used_at.items() if now - at < pause}
        self._used_at[command_id, user_id] = now

    # ---------------------------------------------------------------- reading

    def _trouble(self, spec: dict) -> str | None:
        if problem := self.registry.trouble(spec["name"]):
            return problem
        if spec["who"] == "role" and self.guild and self.guild.get_role(int(spec["role_id"])) is None:
            return "The role that can use it no longer exists, so only administrators can."
        return None

    def _tool(self, tool: Tool) -> dict:
        mine = self.guild.me.guild_permissions if self.guild else None
        missing = [title_of(name) for name in tool.needs if mine and not getattr(mine, name)]
        on = tool.name not in self._off
        problem = self.registry.trouble(tool.name) if on else None
        if on and not problem and missing:
            problem = f"The bot needs {' and '.join(missing)}."
        return {"name": tool.name, "summary": tool.summary, "who": tool.who, "on": on, "problem": problem}

    def overview(self) -> dict:
        guild = self.guild
        return {
            "connected": guild is not None, "server": guild.name if guild else None,
            "members": guild.member_count if guild else None,
            "roles": [{"id": str(role.id), "name": role.name} for role in sorted(guild.roles, reverse=True)
                      if not role.is_default()] if guild else [],
            "commands": [
                {"id": str(command["id"]), "spec": command["spec"], "uses": command["uses"],
                 "asks": [name for name, asked in zip(("member", "text"), asks_for(command["spec"]), strict=True)
                          if asked],
                 "problem": self._trouble(command["spec"])}
                for command in self._commands
            ],
            "tools": [self._tool(tool) for tool in TOOLS],
            "clears": [
                {"channel_id": str(job.channel.id), "channel": job.channel.name, "state": job.state,
                 "deleted": job.deleted, "failed": job.failed, "by": job.actor.display_name,
                 "problem": job.plain_problem()}
                for job in reversed(self.clearing.jobs.values())
            ],
            "problem": self.registry.problem or None,
            "limits": {"commands": MAX_COMMANDS, "name": MAX_NAME, "description": MAX_DESCRIPTION,
                       "title": MAX_TITLE, "address": MAX_ADDRESS, "text": MAX_TEXT},
        }
