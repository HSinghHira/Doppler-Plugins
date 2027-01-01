"""Auto Setup: the channels, roles, permissions, settings and messages a plugin needs, with one button.

What a plugin needs is in its recipe.py. Nothing changes before the operator has
seen the plan, existing channels and roles keep their permissions, and whatever
is made is written down first, so that it can be undone.

Every plugin with Auto Setup has the same copy of this file, because plugins
cannot import from each other. Change template/shared/auto_setup.py.tmpl, then
run scripts/sync_shared.py.
"""

import asyncio
import functools
import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass

import discord
from aiohttp import web

from dopplerbot.plugins.api import PluginSetting, SettingType

KEY = "auto_setup"
# Goes into the plugin's SETTINGS. It remembers what was made, for undoing it.
MEMORY = PluginSetting(KEY, SettingType.TEXT, default="", label="Auto Setup", hidden=True)
VERIFIER_ID = "verifier"
REASON, UNDO_REASON = "Auto Setup", "Undoing the Auto Setup"
COLOUR = 0x4F46E5
MAX_BODY = 64 * 1024
TEXT, VOICE, CATEGORY, ROLE, WAIT = "text", "voice", "category", "role", "wait"
READ, WRITE, STAFF = "read", "write", "staff"
NEW, NONE, PLACE = "new", "none", "place"

POSTING = ("view_channel", "send_messages", "embed_links")
# A plugin never hands out a role with these, however it is called.
POWERS = (
    "administrator", "manage_guild", "manage_roles", "manage_channels", "manage_messages", "manage_threads",
    "manage_webhooks", "manage_nicknames", "kick_members", "ban_members", "moderate_members", "mention_everyone",
    "view_audit_log",
)


def bits(*names: str) -> int:
    return discord.Permissions(**dict.fromkeys(names, True)).value


VIEW = bits("view_channel")
WRITING = bits("send_messages", "create_public_threads", "create_private_threads")
FOR_STAFF = bits("view_channel", "send_messages", "read_message_history")
FOR_BOT = bits(
    *POSTING, "attach_files", "read_message_history", "add_reactions", "manage_messages", "manage_threads",
    "create_public_threads", "create_private_threads", "send_messages_in_threads",
)
FOR_BOT_VOICE = bits("view_channel", "connect", "manage_channels", "move_members")


@dataclass(frozen=True)
class Piece:
    """A channel or role the plugin needs.

    `setting` is where its ID is saved. A `WAIT` role is the one members get
    from Verifier: it is only asked for, never made, and `gate` is the setting
    and value that make the plugin wait for it. With `must`, the plugin does
    nothing next to Verifier until it is chosen.
    """

    key: str
    kind: str
    label: str
    name: str = ""
    setting: str = ""
    access: str = READ
    optional: bool = False
    wanted: bool = True         # For optional ones: whether it is made unless somebody decides otherwise.
    given: bool = False         # The bot hands this role out.
    notified: bool = False      # The bot mentions this role.
    needs: tuple[str, ...] = POSTING
    topic: str = ""
    intro: tuple[str, str] | None = None    # Title and text of the first message in a new channel.
    inside: str = ""            # The category piece it belongs in.
    gate: tuple[str, str] | None = None
    must: bool = False


class AutoSetupError(Exception):
    """Expected, and shown to whoever asked."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


class Recipe:
    """What one plugin needs. `using` holds the chosen ID for each piece, and 0 for those left out."""

    pieces: tuple[Piece, ...] = ()
    place = True        # Offer a category for the new channels.

    def __init__(self, plugin):
        self.plugin, self.settings = plugin, plugin.settings
        self.service = getattr(plugin, "service", None)

    async def wanted(self) -> tuple[Piece, ...]:
        return self.pieces

    async def current(self, piece: Piece) -> int:
        """The channel or role in use already, if no setting holds it."""
        return 0

    async def steps(self, using: dict[str, int], names: dict[str, str]) -> list[str]:
        """What `finish` is going to do. In `using`, -1 stands for what is still to be made."""
        return []

    async def values(self, using: dict[str, int]) -> dict:
        """More settings to change."""
        return {}

    async def finish(self, guild, using: dict[str, int], done: dict) -> list[str]:
        """Post the messages. What `undo` needs goes into `done`. Returns what the operator should know."""
        return []

    async def undo(self, guild, done: dict):
        """Take back what `finish` did."""

    async def message(self) -> tuple[int, int]:
        """The channel and ID of the message with the buttons, or zeros."""
        return 0, 0

    async def problems(self, guild) -> list[str]:
        """What the plugin itself knows to be in the way, for the check."""
        return []


def nice(permission: str) -> str:
    return permission.replace("_", " ").replace("guild", "server").title()


def usable(me) -> int:
    """What the bot may put into a channel's permissions: only what it has itself."""
    own = me.guild_permissions
    return own.value if own.administrator else own.value & ~bits("manage_roles")


def explanation(error: Exception) -> str | None:
    """The message of an expected error of this plugin."""
    message = getattr(error, "message", None)
    return message if isinstance(message, str) else None


@contextmanager
def explain(action: str):
    try:
        yield
    except discord.Forbidden as error:
        raise AutoSetupError(f"Discord did not allow the bot to {action}. Check its permissions.", 409) from error
    except (discord.HTTPException, OSError, TimeoutError) as error:
        raise AutoSetupError(f"Discord could not {action} right now. Run the setup again in a moment.", 502) from error


async def is_posted(guild, channel_id: int, message_id: int) -> bool:
    """Whether a message still exists. When Discord does not say, it is taken to be there."""
    channel = guild.get_channel(channel_id) if message_id else None
    if not isinstance(channel, discord.TextChannel):
        return False
    try:
        await channel.fetch_message(message_id)
    except discord.NotFound:
        return False
    except discord.HTTPException:
        pass
    return True


async def delete_message(guild, channel_id: int, message_id: int):
    """For undoing. A message that cannot be deleted any more is in nobody's way."""
    channel = guild.get_channel(channel_id)
    if isinstance(channel, discord.TextChannel) and message_id:
        try:
            await channel.get_partial_message(message_id).delete()
        except discord.HTTPException:
            pass


class AutoSetup:
    def __init__(self, plugin, recipe: Recipe):
        self.plugin, self.recipe = plugin, recipe
        self.bot, self.log, self.settings = plugin.bot, plugin.log, plugin.settings
        self.task: asyncio.Task | None = None
        self.stopping = False
        self.progress = self._progress(None, False)

    @staticmethod
    def _progress(kind: str | None, running: bool) -> dict:
        return {"kind": kind, "running": running, "text": "", "error": None, "notes": []}

    @property
    def guild(self) -> discord.Guild | None:
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        # Without its own member, the server is unavailable.
        return guild if guild is not None and guild.me is not None else None

    def _connected(self) -> discord.Guild:
        if self.guild is None:
            raise AutoSetupError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return self.guild

    # ----------------------------------------------------------------- memory

    async def _memory(self) -> dict:
        try:
            memory = json.loads(await self.settings.get(KEY) or "{}")
        except ValueError:
            memory = {}
        memory = memory if isinstance(memory, dict) else {}
        return {"created": [], "settings": {}, "done": {}, **memory}

    async def _remember(self, memory: dict):
        empty = not (memory["created"] or memory["settings"] or memory["done"])
        await self.settings.set(KEY, "" if empty else json.dumps(memory))

    @staticmethod
    def _find(guild, kind: str, item_id: int):
        item = (guild.get_role if kind in (ROLE, WAIT) else guild.get_channel)(item_id) if item_id else None
        types = {TEXT: discord.TextChannel, VOICE: discord.VoiceChannel, CATEGORY: discord.CategoryChannel}
        return item if item is not None and isinstance(item, types.get(kind, object)) else None

    # --------------------------------------------------------------- planning

    @property
    def _verifier(self) -> bool:
        # Installed rather than running, because it may only be off for a moment.
        return VERIFIER_ID in getattr(getattr(self.bot, "plugins", None), "manifests", ())

    async def _asked(self) -> list[Piece]:
        """The pieces to ask about. Verifier's role is only one of them where it matters."""
        config, found = await self.settings.all(), []
        for piece in await self.recipe.wanted():
            if piece.kind == WAIT and not config[piece.setting]:
                decided = piece.gate and config[piece.gate[0]] == "always"
                if decided or not self._verifier:
                    continue
            found.append(piece)
        return found

    def _usable(self, guild, piece: Piece) -> list[tuple[str, object]]:
        """Existing channels or roles that could be used, with the category they are in."""
        if piece.kind in (ROLE, WAIT):
            return [
                ("", role) for role in sorted(guild.roles, reverse=True)
                if not role.is_default() and not (piece.given and (
                    role.managed or role >= guild.me.top_role or any(getattr(role.permissions, p) for p in POWERS)))
            ]
        if piece.kind == CATEGORY:
            return [("", category) for category in guild.categories]
        kind = discord.VoiceChannel if piece.kind == VOICE else discord.TextChannel
        return [(category.name if category else "", channel)
                for category, channels in guild.by_category() for channel in channels if isinstance(channel, kind)]

    @staticmethod
    def _sign(kind: str) -> str:
        return {TEXT: "#", ROLE: "@", WAIT: "@"}.get(kind, "")

    async def _default(self, guild, piece: Piece, existing: list, memory: dict) -> str:
        ids = {item.id for _, item in existing}
        made = [entry["id"] for entry in memory["created"] if entry["key"] == piece.key]
        config = await self.settings.get(piece.setting) if piece.setting else 0
        for item_id in (config, await self.recipe.current(piece), *reversed(made)):
            if item_id in ids:
                return str(item_id)
        if piece.kind in (ROLE, WAIT):
            # Another plugin may have made it. Channels are never taken over just for their name.
            wanted = "verified" if piece.kind == WAIT else piece.name.casefold()
            same = [item.id for _, item in existing if item.name.casefold() == wanted]
            if same:
                return str(same[0])
        return NONE if piece.kind == WAIT or (piece.optional and not piece.wanted) else NEW

    async def _rows(self, guild, pieces: list[Piece], choices: dict, memory: dict) -> list[dict]:
        rows = []
        for piece in pieces:
            existing, sign = self._usable(guild, piece), self._sign(piece.kind)
            options = [] if piece.kind == WAIT else [{"value": NEW, "label": f"Create {sign}{piece.name}"}]
            if piece.optional or piece.kind == WAIT:
                options.append({"value": NONE, "label": "Nobody has to wait" if piece.kind == WAIT else "Leave out"})
            options += [{"value": str(item.id), "label": f"{sign}{item.name}", "group": group}
                        for group, item in existing]
            values = {option["value"] for option in options}
            chosen = choices.get(piece.key)
            if chosen not in values:
                chosen = await self._default(guild, piece, existing, memory)
            rows.append({"key": piece.key, "label": piece.label, "value": chosen, "options": options})
        if self.recipe.place and any(piece.kind == TEXT for piece in pieces):
            options = [{"value": NONE, "label": "No category"}]
            options += [{"value": str(category.id), "label": category.name} for category in guild.categories]
            chosen = choices.get(PLACE)
            rows.append({"key": PLACE, "label": "Put new channels in", "options": options,
                         "value": chosen if chosen in {option["value"] for option in options} else NONE})
        return rows

    async def plan(self, choices: dict | None = None) -> dict:
        """What the setup would do now. Nothing is changed."""
        guild, memory = self._connected(), await self._memory()
        pieces = await self._asked()
        rows = await self._rows(guild, pieces, choices or {}, memory)
        chosen = {row["key"]: row["value"] for row in rows}
        names = {}
        for row in rows:
            label = next(option["label"] for option in row["options"] if option["value"] == row["value"])
            names[row["key"]] = "" if row["value"] == NONE else label.removeprefix("Create ")
        staff = names.get("staff", "")

        steps = []
        for piece in pieces:
            if chosen[piece.key] == NEW:
                steps.append(self._describe(piece, names[piece.key], staff))
            elif chosen[piece.key] != NONE and piece.kind != WAIT:
                steps.append(f"Use {names[piece.key]} as it is.")
        makes = NEW in chosen.values()
        # An ID that no setting has yet stands for what is still to be made.
        using = {piece.key: {NEW: -1, NONE: 0}.get(chosen[piece.key]) for piece in pieces}
        using = {key: int(chosen[key]) if value is None else value for key, value in using.items()}
        labels = {setting.key: setting.label for setting in self.settings.schema}
        changed = [labels[key] for key, value in (await self._values(pieces, using)).items()
                   if await self.settings.get(key) != value]
        if changed:
            steps.append(f"Fill in these settings: {', '.join(changed)}.")
        if any(piece.intro and chosen[piece.key] == NEW for piece in pieces):
            steps.append("Post a short explanation in each new channel for members.")
        ending = await self.recipe.steps(using, names)
        steps += ending
        if not (makes or changed or ending):
            steps = []
        place = self._find(guild, CATEGORY, int(chosen[PLACE])) if chosen.get(PLACE, NONE) != NONE else None
        blockers, warnings = self._check(guild, pieces, chosen, place)
        shown = json.dumps([chosen, steps, blockers])
        return {
            "rows": rows, "steps": steps, "blockers": blockers, "warnings": warnings,
            "plan": hashlib.sha256(shown.encode()).hexdigest(),
        }

    @staticmethod
    def _describe(piece: Piece, name: str, staff: str) -> str:
        if piece.kind == ROLE:
            return f"Create the role {name}, without any permissions."
        if piece.kind in (CATEGORY, VOICE):
            return f"Create the {'category' if piece.kind == CATEGORY else 'voice channel'} {name}."
        return f"Create {name}. " + {
            READ: "Members can read it, but not write there.",
            WRITE: "Members can read it and write there.",
            STAFF: f"Only {staff + ' and ' if staff else ''}administrators can see it.",
        }[piece.access]

    async def _values(self, pieces: list[Piece], using: dict[str, int]) -> dict:
        values = {}
        for piece in pieces:
            if using[piece.key] and piece.setting:
                values[piece.setting] = using[piece.key]
                if piece.gate:
                    values[piece.gate[0]] = piece.gate[1]
        return {**values, **await self.recipe.values(using)}

    def _check(self, guild, pieces: list[Piece], chosen: dict, place) -> tuple[list[str], list[str]]:
        """What is in the way, and what the operator should think about."""
        blockers, warnings, needed = [], [], set()
        everyone, me = guild.default_role, guild.me
        for piece in pieces:
            value = chosen[piece.key]
            if value == NEW:
                needed.add("manage_roles" if piece.kind == ROLE else "manage_channels")
                if piece.kind == TEXT:
                    needed.update(piece.needs)
                elif piece.kind == VOICE:
                    needed.update(("view_channel", "connect", "move_members"))
            elif value == NONE:
                if piece.kind == WAIT and piece.must:
                    blockers.append(
                        "Verifier is installed. Choose the role that it gives to verified members, so that nobody "
                        "gets in unverified. If there is none yet, run the setup on the Verifier page first.")
            elif piece.kind == TEXT:
                channel = guild.get_channel(int(value))
                here = channel.permissions_for(me)
                if missing := [nice(name) for name in piece.needs if not getattr(here, name)]:
                    blockers.append(f"The bot needs {', '.join(missing)} in #{channel.name}.")
                if piece.access == STAFF and channel.permissions_for(everyone).view_channel:
                    warnings.append(f"Everybody can see #{channel.name}, and with it what is meant for staff.")
            elif piece.kind == ROLE and piece.notified and not me.guild_permissions.mention_everyone:
                role = guild.get_role(int(value))
                if not role.mentionable:
                    warnings.append(f"@{role.name} is not notified. Make the role mentionable, or give the bot "
                                    "Mention Everyone.")
        if missing := sorted(nice(name) for name in needed if not getattr(me.guild_permissions, name)):
            blockers.insert(0, "Give the bot these permissions in Server Settings > Roles: " + ", ".join(missing) + ".")
        elif place is not None and "manage_channels" in needed:
            here = place.permissions_for(me)
            if not (here.view_channel and here.manage_channels):
                blockers.append(f"The bot needs View Channel and Manage Channels in the category {place.name}.")
        public = [piece for piece in pieces
                  if piece.kind == TEXT and piece.access != STAFF and chosen[piece.key] == NEW]
        opened = any(role.permissions.view_channel and not role.managed and not role.permissions.administrator
                     for role in guild.roles if not role.is_default())
        if public and place is None and not everyone.permissions.view_channel and not opened \
                and not any(piece.kind == WAIT and chosen[piece.key] != NONE for piece in pieces):
            warnings.append("Members cannot see new channels by default on this server. Afterwards, allow a role to "
                            "see the channels for members.")
        return blockers, warnings

    # --------------------------------------------------------------- checking

    async def check(self) -> dict:
        """Whether everything in use exists and has the right permissions. Nothing is changed."""
        guild, memory, config = self._connected(), await self._memory(), await self.settings.all()
        found: list[dict] = []

        def add(level: str, text: str):
            if all(entry["text"] != text for entry in found):
                found.append({"level": level, "text": text})

        pieces, items = await self._asked(), {}
        for piece in pieces:
            saved = config[piece.setting] if piece.setting else 0
            made = [entry["id"] for entry in reversed(memory["created"]) if entry["key"] == piece.key]
            candidates = [saved] if saved else [await self.recipe.current(piece), *made]
            items[piece.key] = next(
                (item for item_id in candidates if (item := self._find(guild, piece.kind, item_id))), None)
            if items[piece.key] is not None:
                continue
            if saved:
                add("error", f"{piece.label}: what is chosen no longer exists or cannot be used. Choose another one.")
            elif piece.kind == WAIT:
                if piece.must:
                    add("error", "Verifier is installed, but its verified role is not chosen, so nothing happens here.")
            elif not piece.optional:
                add("error", f"{piece.label}: nothing is set up yet.")
        waiting = next((items[piece.key] for piece in pieces if piece.kind == WAIT), None)
        for piece in pieces:
            if (item := items[piece.key]) is not None:
                name, before = f"{self._sign(piece.kind)}{item.name}", len(found)
                if piece.kind in (ROLE, WAIT):
                    self._check_role(guild, piece, item, add)
                elif piece.kind != CATEGORY:
                    self._check_channel(guild, piece, item, items.get("staff"), waiting, add)
                if len(found) == before:
                    add("good", f"{name} is set up properly.")
        channel_id, message_id = await self.recipe.message()
        if message_id:
            if await is_posted(guild, channel_id, message_id):
                add("good", f"The message is posted in #{guild.get_channel(channel_id).name}.")
            else:
                add("error", "The message that was posted for members is gone. Run Auto Setup to post it again.")
        for problem in await self.recipe.problems(guild):
            add("warning", problem)
        order = {"error": 0, "warning": 1, "good": 2}
        return {"items": sorted(found, key=lambda entry: order[entry["level"]])}

    @staticmethod
    def _check_role(guild, piece: Piece, role, add):
        me = guild.me
        if role.is_default():
            add("error", f"{piece.label}: choose a role other than @everyone.")
        if piece.given:
            if role.managed:
                add("error", f"@{role.name} belongs to an integration, so the bot cannot give it.")
            elif not me.guild_permissions.manage_roles:
                add("error", f"The bot needs Manage Roles to give @{role.name}.")
            elif role >= me.top_role:
                add("error", f"Move the bot's own role above @{role.name} in Server Settings > Roles.")
            if powers := [nice(name) for name in POWERS if getattr(role.permissions, name)]:
                add("error", f"@{role.name} has staff permissions: {', '.join(powers)}.")
        if piece.notified and not role.mentionable and not me.guild_permissions.mention_everyone:
            add("warning", f"@{role.name} is not notified. Make the role mentionable, or give the bot Mention "
                           "Everyone.")

    @staticmethod
    def _check_channel(guild, piece: Piece, channel, staff, waiting, add):
        everyone, name = guild.default_role, f"#{channel.name}"
        needs = ("view_channel", "connect", "manage_channels", "move_members") if piece.kind == VOICE else piece.needs
        here = channel.permissions_for(guild.me)
        if missing := [nice(need) for need in needs if not getattr(here, need)]:
            add("error", f"The bot needs {', '.join(missing)} in {name}.")
        if piece.access == STAFF:
            if channel.permissions_for(everyone).view_channel:
                add("error", f"Everybody can see {name}, but it is meant for staff. Take View Channel from @everyone.")
            if staff is not None and not channel.permissions_for(staff).view_channel:
                add("warning", f"@{staff.name} cannot see {name}.")
            return
        # Where @everyone sees nothing by default, some other role lets members in.
        members = [waiting] if waiting is not None else [
            role for role in guild.roles
            if role.is_default() or not (role.managed or any(getattr(role.permissions, power) for power in POWERS))]
        rights = [channel.permissions_for(role) for role in members]
        if not any(right.view_channel for right in rights):
            add("warning", f"Members cannot see {name}.")
        elif piece.kind == VOICE:
            if not any(right.view_channel and right.connect for right in rights):
                add("warning", f"Members cannot join {name}.")
        elif piece.access == READ:
            right = channel.permissions_for(waiting or everyone)
            if right.view_channel and right.send_messages:
                add("warning", f"Members can write in {name}. Take Send Messages from @everyone there to keep it tidy.")
        elif not any(right.view_channel and right.send_messages for right in rights):
            add("warning", f"Members cannot write in {name}.")

    # ---------------------------------------------------------------- running

    def _begin(self, kind: str):
        if self.stopping:
            raise AutoSetupError("The plugin is restarting. Try again in a moment.", 503)
        if self.progress["running"]:
            raise AutoSetupError("Auto Setup is already running. Wait until it is done.", 409)
        # Before anything is awaited, so that a second press cannot start another.
        self.progress = self._progress(kind, True)

    async def start(self, choices: dict, shown: str) -> dict:
        """Carry out the plan the operator has seen, or refuse if it is not the same any more."""
        self._begin("setup")
        try:
            plan = await self.plan(choices)
            if plan["blockers"]:
                raise AutoSetupError(plan["blockers"][0], 409)
            if plan["plan"] != shown:
                raise AutoSetupError("The server has changed since you looked. Check the plan again.", 409)
            if not plan["steps"]:
                raise AutoSetupError("There is nothing left to set up.", 409)
            pieces = await self._asked()
        except BaseException:
            self.progress["running"] = False
            raise
        chosen = {row["key"]: row["value"] for row in plan["rows"]}
        self.task = asyncio.create_task(self._run(self._setup(pieces, chosen)), name="auto-setup")
        return self.progress

    async def _run(self, work):
        progress = self.progress
        try:
            await work
        except Exception as error:
            progress["error"] = explanation(error)
            if progress["error"] is None:
                self.log.exception("Auto Setup failed.")
                progress["error"] = "Something went wrong. The details are in the bot's log."
        finally:
            progress["running"] = False

    def _doing(self, text: str):
        if self.stopping:
            raise AutoSetupError("The plugin was restarted meanwhile. Run the setup again to go on.", 503)
        self.progress["text"] = text

    async def _setup(self, pieces: list[Piece], chosen: dict):
        guild, memory = self._connected(), await self._memory()
        using = {piece.key: 0 if chosen[piece.key] in (NEW, NONE) else int(chosen[piece.key]) for piece in pieces}
        place = int(chosen[PLACE]) if chosen.get(PLACE, NONE) != NONE else 0
        # Roles first, because channels refer to them, and categories before what is in them.
        order = {ROLE: 0, CATEGORY: 1}
        for piece in sorted(pieces, key=lambda piece: order.get(piece.kind, 2)):
            if chosen[piece.key] != NEW:
                continue
            self._doing(f"Creating {self._sign(piece.kind)}{piece.name}")
            item = await self._make(guild, piece, using, pieces, place)
            using[piece.key] = item.id
            memory["created"].append({"key": piece.key, "kind": piece.kind, "id": item.id, "greeted": not piece.intro})
            await self._remember(memory)
            await self._announced(guild, piece.kind, item.id)

        self._doing("Saving the settings")
        for key, value in (await self._values(pieces, using)).items():
            before = await self.settings.get(key)
            if before != value:
                memory["settings"][key] = {"before": memory["settings"].get(key, {}).get("before", before),
                                           "after": value}
                await self._remember(memory)
                await self.settings.set(key, value)

        self._doing("Posting the messages")
        await self._greet(guild, pieces, using, memory)
        try:
            self.progress["notes"] += await self.recipe.finish(guild, using, memory["done"])
        finally:
            await self._remember(memory)

    async def _make(self, guild, piece: Piece, using: dict, pieces: list[Piece], place: int):
        with explain(f"create {self._sign(piece.kind)}{piece.name}"):
            if piece.kind == ROLE:
                # Without Mention Everyone, the bot can only notify roles that everybody can mention.
                mentionable = piece.notified and not guild.me.guild_permissions.mention_everyone
                return await guild.create_role(
                    name=piece.name, permissions=discord.Permissions.none(), mentionable=mentionable, reason=REASON)
            if piece.kind == CATEGORY:
                return await guild.create_category(piece.name, reason=REASON)
            category = self._find(guild, CATEGORY, using[piece.inside] if piece.inside else place)
            waiting = next((using[other.key] for other in pieces if other.kind == WAIT), 0)
            rules = self._overwrites(guild, piece, category, guild.get_role(using.get("staff", 0)),
                                     guild.get_role(waiting))
            if piece.kind == VOICE:
                return await guild.create_voice_channel(
                    piece.name, category=category, overwrites=rules, reason=REASON)
            return await guild.create_text_channel(
                piece.name, category=category, overwrites=rules, topic=piece.topic or None, reason=REASON)

    @staticmethod
    def _overwrites(guild, piece: Piece, category, staff, waiting) -> dict:
        """The permissions of a new channel. Discord does not take over those of the category by itself."""
        own, everyone, pairs = usable(guild.me), guild.default_role, {}

        def add(target, allow: int = 0, deny: int = 0):
            old_allow, old_deny = pairs.get(target, (0, 0))
            pairs[target] = (old_allow & ~deny | allow, old_deny & ~allow | deny)

        if piece.access == STAFF:
            # Not the category's: a role that it lets in would see what is meant for staff.
            add(everyone, deny=VIEW)
            if staff is not None:
                add(staff, allow=FOR_STAFF)
        else:
            for target, overwrite in category.overwrites.items() if category is not None else ():
                if target.id != guild.me.id:
                    allow, deny = (side.value for side in overwrite.pair())
                    add(target, allow & ~WRITING if piece.access == READ else allow, deny)
            if piece.access == READ and piece.kind == TEXT:
                add(everyone, deny=WRITING)
            if waiting is not None and not everyone.permissions.view_channel and not waiting.permissions.view_channel:
                add(waiting, allow=VIEW)
        add(guild.me, allow=FOR_BOT_VOICE if piece.kind == VOICE else FOR_BOT)
        return {
            target: discord.PermissionOverwrite.from_pair(
                discord.Permissions(allow & own), discord.Permissions(deny & own))
            for target, (allow, deny) in pairs.items() if (allow | deny) & own
        }

    async def _announced(self, guild, kind: str, item_id: int):
        """discord.py only knows something new once Discord has announced it as well."""
        for _ in range(50):
            if self._find(guild, kind, item_id) is not None:
                return
            await asyncio.sleep(0.1)
        raise AutoSetupError("Discord is slow to confirm what was created. Run the setup again in a minute.", 502)

    async def _greet(self, guild, pieces: list[Piece], using: dict, memory: dict):
        for piece in pieces:
            entry = next((e for e in memory["created"] if e["id"] == using[piece.key] and not e["greeted"]), None)
            if entry is None or piece.intro is None:
                continue
            title, text = piece.intro
            channel = guild.get_channel(entry["id"])
            with explain(f"post in #{channel.name}"):
                await channel.send(embed=discord.Embed(title=title, description=text, colour=COLOUR),
                                   allowed_mentions=discord.AllowedMentions.none())
            entry["greeted"] = True
            await self._remember(memory)

    # ------------------------------------------------------------------- undo

    def _name(self, guild, entry: dict) -> str | None:
        item = self._find(guild, entry["kind"], entry["id"])
        return None if item is None else f"{self._sign(entry['kind'])}{item.name}"

    async def undoable(self) -> dict | None:
        """What undoing would take back, or None."""
        guild, memory = self.guild, await self._memory()
        if guild is None or not (memory["created"] or memory["settings"] or memory["done"]):
            return None
        labels = {setting.key: setting.label for setting in self.settings.schema}
        return {
            "created": [name for entry in memory["created"] if (name := self._name(guild, entry))],
            "settings": [labels[key] for key in memory["settings"] if key in labels],
        }

    async def status(self) -> dict:
        return {"connected": self.guild is not None, "progress": self.progress,
                "undo": None if self.progress["running"] else await self.undoable()}

    async def start_undo(self, delete: bool) -> dict:
        self._begin("undo")
        try:
            self._connected()
            if await self.undoable() is None:
                raise AutoSetupError("There is no setup to undo.", 409)
        except BaseException:
            self.progress["running"] = False
            raise
        self.task = asyncio.create_task(self._run(self._undo(delete)), name="auto-setup-undo")
        return self.progress

    async def _undo(self, delete: bool):
        guild, memory = self._connected(), await self._memory()
        notes = self.progress["notes"]
        self._doing("Taking back the messages")
        if memory["done"]:
            await self.recipe.undo(guild, memory["done"])
            memory["done"] = {}
            await self._remember(memory)
        self._doing("Putting the settings back")
        declared = {setting.key: setting for setting in self.settings.schema}
        for key, change in list(memory["settings"].items()):
            if key in declared:
                if await self.settings.get(key) == change["after"]:
                    await self.settings.set(key, change["before"])
                else:
                    notes.append(f"Left as it is, because somebody changed it since: {declared[key].label}.")
            del memory["settings"][key]
            await self._remember(memory)
        ours = {entry["id"] for entry in memory["created"]}
        for entry in reversed(memory["created"][:]):
            if delete:
                self._doing("Deleting what was created")
                await self._delete(guild, entry, ours, notes)
            memory["created"].remove(entry)
            await self._remember(memory)

    async def _delete(self, guild, entry: dict, ours: set[int], notes: list[str]):
        item = self._find(guild, entry["kind"], entry["id"])
        if item is None:
            return
        name = self._name(guild, entry)
        if entry["kind"] == CATEGORY and any(channel.id not in ours for channel in item.channels):
            notes.append(f"{name} was not deleted, because there are other channels in it.")
            return
        if entry["kind"] == ROLE:
            used = [channel.name for channel in guild.channels if channel.id not in ours and item in channel.overwrites]
            if used:
                notes.append(f"{name} was not deleted, because it has permissions in: {', '.join(used)}.")
                return
        with explain(f"delete {name}"):
            try:
                await item.delete(reason=UNDO_REASON)
            except discord.NotFound:
                pass    # Somebody was faster.

    async def stop(self, patience: float = 8.0):
        """Before the plugin's own work stops, and before Doppler closes the database."""
        self.stopping = True
        if self.task is not None and not self.task.done():
            await asyncio.wait([self.task], timeout=patience)
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    # -------------------------------------------------------------- dashboard

    def add_endpoints(self) -> bool:
        """For the plugin's page. Without trust there is no page, which the plugin has already logged."""
        routes = (
            ("GET", "/auto-setup", self._get), ("POST", "/auto-setup/plan", self._plan),
            ("POST", "/auto-setup", self._start), ("POST", "/auto-setup/undo", self._start_undo),
            ("GET", "/auto-setup/check", self._check_now),
        )
        try:
            for method, path, handler in routes:
                self.plugin.ctx.add_endpoint(method, path, self._guarded(handler))
        except PermissionError:
            return False
        return True

    def _guarded(self, handler):
        @functools.wraps(handler)
        async def answer(request):
            try:
                return await handler(request)
            except Exception as error:
                message, status = explanation(error), getattr(error, "status", 400)
                if message is None:
                    self.log.exception("An Auto Setup request failed.")
                    message, status = "Something went wrong. The details are in the bot's log.", 500
                return web.json_response({"message": message}, status=status)

        return answer

    @staticmethod
    async def _read(request) -> dict:
        if (request.content_length or 0) > MAX_BODY:
            raise AutoSetupError("The request is too large.", 413)
        raw = await request.read()
        if len(raw) > MAX_BODY:
            raise AutoSetupError("The request is too large.", 413)
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            raise AutoSetupError("The request is not valid JSON.") from None
        if not isinstance(body, dict):
            raise AutoSetupError("The request must be a JSON object.")
        return body

    @staticmethod
    def _choices(body: dict) -> dict:
        choices = body.get("choices", {})
        if not isinstance(choices, dict) or any(not isinstance(value, str) for value in choices.values()):
            raise AutoSetupError("'choices' must be a JSON object with texts.")
        return choices

    async def _get(self, request) -> dict:
        return await self.status()

    async def _plan(self, request) -> dict:
        return await self.plan(self._choices(await self._read(request)))

    async def _check_now(self, request) -> dict:
        return await self.check()

    async def _start(self, request) -> dict:
        body = await self._read(request)
        if not isinstance(body.get("plan"), str):
            raise AutoSetupError("Look at the plan before you start the setup.")
        return await self.start(self._choices(body), body["plan"])

    async def _start_undo(self, request) -> dict:
        delete = (await self._read(request)).get("delete", False)
        if type(delete) is not bool:
            raise AutoSetupError("'delete' must be true or false.")
        return await self.start_undo(delete)
