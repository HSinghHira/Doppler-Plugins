"""Auto Setup: the channels, roles, permissions, settings and messages a plugin needs, with one button.

What a plugin needs is in its recipe.py. Nothing changes before the operator has
seen the plan, and whatever is made or changed is written down, so that it can
be undone. In existing channels, only permissions change, and only when the plan
says so.

Every plugin with Auto Setup has the same copy of this file, because plugins
cannot import from each other. Change template/shared/auto_setup.py.tmpl, then
run scripts/sync_shared.py.
"""

import asyncio
import functools
import hashlib
import json
import re
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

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
# What the operator can set for members, staff and other roles in a channel.
RIGHTS = {
    TEXT: {
        "view": ("See the channel", ("view_channel",)),
        "history": ("Read older messages", ("read_message_history",)),
        "send": ("Write messages", ("send_messages",)),
        "react": ("Add reactions", ("add_reactions",)),
        "files": ("Send files and link previews", ("attach_files", "embed_links")),
        "start": ("Start threads", ("create_public_threads", "create_private_threads")),
        "threads": ("Write in threads", ("send_messages_in_threads",)),
        "commands": ("Use slash commands", ("use_application_commands",)),
        "mention": ("Mention everyone and all roles", ("mention_everyone",)),
        "manage": ("Delete and pin messages", ("manage_messages",)),
    },
    VOICE: {
        "view": ("See the channel", ("view_channel",)),
        "connect": ("Join", ("connect",)),
        "speak": ("Speak", ("speak",)),
        "stream": ("Share video and screen", ("stream",)),
        "send": ("Write in the chat", ("send_messages",)),
    },
}
# 1 allows, -1 denies, and 0 leaves it to the server's roles. What is not listed is 0.
PRESETS = {
    READ: {"members": {"send": -1, "start": -1}},
    WRITE: {},
    STAFF: {"members": {"view": -1}, "staff": {"view": 1, "history": 1, "send": 1}},
}
SLOW = (0, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 21600)
MAX_EXTRA = 10      # Other roles with permissions of their own, for each channel.
COLOUR_TEXT = re.compile(r"#[0-9a-fA-F]{6}")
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

    In a `locked` channel, members only press buttons. If the operator chooses an
    existing one, its permissions are changed as well unless they say otherwise,
    as with channels for staff. `uses` names the rights that members need there,
    and `rights` what differs from the PRESETS of its `access`.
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
    locked: bool = False
    uses: tuple[str, ...] = ()
    rights: dict = field(default_factory=dict, hash=False)

    @property
    def defaults(self) -> dict[str, dict[str, int]]:
        preset = PRESETS[self.access] if self.kind == TEXT or self.access == STAFF else {}
        known = {target: dict(values) for target, values in preset.items()}
        for target, values in self.rights.items():
            known[target] = {**known.get(target, {}), **values}
        return known

    @property
    def required(self) -> tuple[str, ...]:
        """What the bot itself needs in the channel."""
        return ("view_channel", "connect", "manage_channels", "move_members") if self.kind == VOICE else self.needs


@dataclass(frozen=True)
class Planned:
    """Stands for a role that is still to be made, or is not Discord's own."""

    name: str
    id: int = -1


@dataclass
class Draft:
    """Everything the operator has decided, checked and completed."""

    pieces: list[Piece]
    rows: list[dict]
    chosen: dict[str, str]
    details: dict[str, dict]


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
        return {"created": [], "settings": {}, "done": {}, "rights": [], "details": {}, **memory}

    @staticmethod
    def _happened(memory: dict) -> bool:
        return bool(memory["created"] or memory["settings"] or memory["done"] or memory["rights"])

    async def _remember(self, memory: dict):
        empty = not self._happened(memory)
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
        current = 0 if piece.key == PLACE else await self.recipe.current(piece)
        for item_id in (config, current, *reversed(made)):
            if item_id in ids:
                return str(item_id)
        if piece.kind in (ROLE, WAIT):
            # Another plugin may have made it. Channels are never taken over just for their name.
            wanted = "verified" if piece.kind == WAIT else piece.name.casefold()
            same = [item.id for _, item in existing if item.name.casefold() == wanted]
            if same:
                return str(same[0])
        return NONE if piece.kind == WAIT or (piece.optional and not piece.wanted) else NEW

    async def _draft(self, guild, memory: dict, choices: dict, details: dict) -> Draft:
        """Complete what the operator chose. Names that they gave replace those of the recipe."""
        pieces, rows, chosen, known = [], [], {}, {}
        asked = await self._asked()
        if self.recipe.place and any(piece.kind == TEXT for piece in asked):
            asked.append(Piece(PLACE, CATEGORY, "Put new channels in", self._title(), optional=True, wanted=False))
        for piece in asked:
            existing, sign = self._usable(guild, piece), self._sign(piece.kind)
            values = {str(item.id) for _, item in existing}
            if piece.kind != WAIT:
                values.add(NEW)
            if piece.optional or piece.kind == WAIT:
                values.add(NONE)
            value = choices.get(piece.key)
            if value not in values:
                value = await self._default(guild, piece, existing, memory)
            fields = self._fields(guild, piece, value, details.get(piece.key, {}), memory["details"].get(piece.key, {}))
            if value == NEW:
                piece = replace(piece, name=fields["name"], topic=fields.get("topic", ""))
            options = [] if piece.kind == WAIT else [{"value": NEW, "label": f"Create {sign}{piece.name}"}]
            if NONE in values:
                label = {WAIT: "Nobody has to wait"}.get(piece.kind, "Leave out")
                options.append({"value": NONE, "label": "No category" if piece.key == PLACE else label})
            options += [{"value": str(item.id), "label": f"{sign}{item.name}", "group": group}
                        for group, item in existing]
            pieces.append(piece)
            chosen[piece.key], known[piece.key] = value, fields
            rows.append({"key": piece.key, "kind": piece.kind, "label": piece.label, "value": value,
                         "options": options, "details": fields})
        return Draft(pieces, rows, chosen, known)

    def _title(self) -> str:
        return self.plugin.ctx.manifest.name[:100]

    @staticmethod
    def _text(given: dict, key: str, default: str, limit: int) -> str:
        value = given.get(key, default)
        if not isinstance(value, str):
            raise AutoSetupError(f"'{key}' must be a text.")
        if len(value := " ".join(value.split())) > limit:
            raise AutoSetupError(f"The {key} can have at most {limit} characters.")
        return value

    @staticmethod
    def _switch(given: dict, key: str, default: bool) -> bool:
        if type(value := given.get(key, default)) is not bool:
            raise AutoSetupError(f"'{key}' must be true or false.")
        return value

    def _fields(self, guild, piece: Piece, value: str, given: dict, wish: dict) -> dict:
        """The details of one piece: what was sent, else what was chosen last time, else what is usual."""
        found = {}
        if value == NEW:
            name = self._text(given, "name", piece.name, 100)
            if piece.kind == TEXT:
                # As Discord writes them.
                name = name.lstrip("# ").replace(" ", "-").lower()
            elif piece.kind == ROLE:
                name = name.lstrip("@ ")
                if name.casefold() in ("everyone", "here"):
                    raise AutoSetupError("A role cannot have this name.")
            found["name"] = name or piece.name
            if piece.kind == TEXT:
                found["topic"] = self._text(given, "topic", piece.topic, 1024)
                found["slow"] = given.get("slow", 0)
                if type(found["slow"]) is not int or found["slow"] not in SLOW:
                    raise AutoSetupError("Choose one of the offered times for slow mode.")
            elif piece.kind == ROLE:
                found["colour"] = given.get("colour", "")
                if not isinstance(found["colour"], str) or found["colour"] and \
                        not COLOUR_TEXT.fullmatch(found["colour"]):
                    raise AutoSetupError("The colour must look like #57F287.")
                found["hoist"] = self._switch(given, "hoist", False)
                # Without Mention Everyone, the bot can only notify roles that everybody can mention.
                found["mentionable"] = self._switch(
                    given, "mentionable", piece.notified and not guild.me.guild_permissions.mention_everyone)
        elif value != NONE and piece.kind in RIGHTS:
            channel = guild.get_channel(int(value))
            # Something the operator asked for stops the setup when it is not possible. What is only usual does not.
            found["asked"] = "set" in given
            usual = not wish.get("keep") and (bool(wish.get("rights")) or piece.access == STAFF or piece.locked)
            found["set"] = self._switch(given, "set", usual)
            here = channel.permissions_for(guild.me)
            found["possible"] = bool(here.view_channel and here.manage_roles)
        if value != NONE and piece.kind in RIGHTS:
            found["rights"] = self._rights(guild, piece, given.get("rights", {}), wish.get("rights", {}))
        return found

    @staticmethod
    def _rights(guild, piece: Piece, given, wish) -> dict[str, dict[str, int]]:
        if not isinstance(given, dict) or any(not isinstance(values, dict) for values in given.values()):
            raise AutoSetupError("'rights' must be a JSON object.")
        rights = {"members": {}, "staff": {}, **piece.defaults}
        for source in (wish, given):
            if source:
                # Whoever is missing in it was taken off the list.
                rights = {key: values for key, values in rights.items() if key in ("members", "staff") or key in source}
            for target, values in source.items():
                if target not in ("members", "staff"):
                    role = guild.get_role(int(target)) if target.isdecimal() and len(target) < 20 else None
                    if role is None or role.is_default():
                        if source is wish:
                            continue    # Deleted since.
                        raise AutoSetupError("One of the roles does not exist any more. Look at the plan again.", 409)
                known = dict(rights.get(target, {}))
                for key, value in values.items():
                    if key not in RIGHTS[piece.kind] or type(value) is not int or value not in (-1, 0, 1):
                        raise AutoSetupError("A permission is not valid.")
                    known[key] = value
                rights[target] = known
        if len(rights) > MAX_EXTRA + 2:
            raise AutoSetupError(f"A channel can have at most {MAX_EXTRA} other roles here.")
        return rights

    async def plan(self, choices: dict | None = None, details: dict | None = None) -> dict:
        """What the setup would do now. Nothing is changed."""
        guild, memory = self._connected(), await self._memory()
        draft = await self._draft(guild, memory, choices or {}, details or {})
        chosen, names = draft.chosen, {}
        for row in draft.rows:
            label = next(option["label"] for option in row["options"] if option["value"] == row["value"])
            names[row["key"]] = "" if row["value"] == NONE else label.removeprefix("Create ")
        staff, waiting = self._people(guild, draft)
        place = self._place(draft)
        pieces = [piece for piece in draft.pieces if piece.key != PLACE]

        steps, needs, changing = [], set(), False
        if place == NEW:
            steps.append(f"Create the category {names[PLACE]}.")
            needs.add("manage_channels")
        for piece in pieces:
            value, fields = chosen[piece.key], draft.details[piece.key]
            if value == NEW:
                needs.add("manage_roles" if piece.kind == ROLE else "manage_channels")
                steps.append(self._describe(guild, piece, names[piece.key], fields, names.get("staff", "")))
            elif value != NONE and piece.kind != WAIT:
                changes = self._changes(guild, piece, guild.get_channel(int(value)), fields, staff, waiting)
                if changes:
                    changing = True
                    needs.add("manage_roles")
                    steps.append(f"Change the permissions of {names[piece.key]}. {self._say(guild, changes)}")
                else:
                    steps.append(f"Use {names[piece.key]} as it is.")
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
        if not (NEW in using.values() or -1 in using.values() or changing or changed or ending):
            steps = []
        blockers, warnings = self._check(guild, pieces, draft, place, staff, waiting)
        shown = json.dumps([chosen, steps, blockers, draft.details])
        return {
            "rows": draft.rows, "steps": steps, "blockers": blockers, "warnings": warnings, "needs": sorted(needs),
            "rights": {kind: [{"key": key, "label": label} for key, (label, _) in rights.items()]
                       for kind, rights in RIGHTS.items()},
            "presets": PRESETS, "slow": SLOW, "waiting": waiting.name if waiting else "",
            "roles": [{"value": str(role.id), "label": role.name} for role in sorted(guild.roles, reverse=True)
                      if not role.is_default()],
            "plan": hashlib.sha256(shown.encode()).hexdigest(),
        }

    @staticmethod
    def _people(guild, draft: Draft) -> tuple:
        """The staff role, and the role that members get from Verifier. A role that is not made yet is `Planned`."""
        found = {}
        for piece in draft.pieces:
            if piece.key == "staff" or piece.kind == WAIT:
                value = draft.chosen[piece.key]
                role = {NEW: Planned(piece.name), NONE: None}.get(value) or (
                    guild.get_role(int(value)) if value not in (NEW, NONE) else None)
                found["staff" if piece.key == "staff" else "waiting"] = role
        return found.get("staff"), found.get("waiting")

    @staticmethod
    def _place(draft: Draft) -> str:
        """The category for new channels: its ID, or whether to make one. None is made for nothing."""
        value = draft.chosen.get(PLACE, NONE)
        new = any(piece.kind == TEXT and draft.chosen[piece.key] == NEW for piece in draft.pieces)
        return value if new else NONE

    @staticmethod
    def _describe(guild, piece: Piece, name: str, fields: dict, staff: str) -> str:
        if piece.kind == ROLE:
            extra = [text for key, text in (("hoist", "shown separately"), ("mentionable", "everybody can mention it"))
                     if fields[key]]
            return f"Create the role {name}, without any permissions{''.join(f', {text}' for text in extra)}."
        if piece.kind == CATEGORY:
            return f"Create the category {name}."
        rights, parts = fields["rights"], []
        members = rights["members"]
        others = {key: values for key, values in rights.items() if key not in ("members", "staff")}
        if members.get("view", 0) < 0:
            inside = [staff] if staff and rights["staff"].get("view", 0) > 0 else []
            inside += [f"@{guild.get_role(int(key)).name}" for key, values in others.items()
                       if values.get("view", 0) > 0]
            parts.append(f"Only {', '.join(inside) + ' and ' if inside else ''}administrators can see it")
        elif piece.kind == TEXT:
            parts.append("Members can read it, but not write there" if members.get("send", 0) < 0
                         else "Members can read it and write there")
        said = {"members": ("view", "send") if piece.kind == TEXT else ("view",), "staff": ()}
        for target, values in rights.items():
            who = {"members": "Members", "staff": staff}.get(target) or ""
            if target not in ("members", "staff"):
                who = f"@{guild.get_role(int(target)).name}"
            usual = piece.defaults.get(target, {})
            differs = {key: value for key, value in values.items()
                       if value and value != usual.get(key, 0) and key not in said.get(target, ())}
            for sign, word in ((1, "yes"), (-1, "no")):
                wanted = [RIGHTS[piece.kind][key][0].lower() for key, value in differs.items() if value == sign]
                if who and wanted:
                    parts.append(f"{who}: {word} to {', '.join(wanted)}")
        if fields.get("slow"):
            parts.append(f"Slow mode of {fields['slow']} seconds")
        kind = "the voice channel " if piece.kind == VOICE else ""
        return f"Create {kind}{name}. " + "".join(f"{part}. " for part in parts).strip() if parts \
            else f"Create {kind}{name}."

    async def _values(self, pieces: list[Piece], using: dict[str, int]) -> dict:
        values = {}
        for piece in pieces:
            if using[piece.key] and piece.setting:
                values[piece.setting] = using[piece.key]
                if piece.gate:
                    values[piece.gate[0]] = piece.gate[1]
        return {**values, **await self.recipe.values(using)}

    def _check(self, guild, pieces: list[Piece], draft: Draft, place: str, staff, waiting) -> tuple[list, list]:
        """What is in the way, and what the operator should think about."""
        blockers, warnings, needed, chosen = [], [], set(), draft.chosen
        everyone, me = guild.default_role, guild.me
        if place == NEW:
            needed.add("manage_channels")
        place = self._find(guild, CATEGORY, int(place)) if place not in (NEW, NONE) else None
        own = me.guild_permissions
        for piece in pieces:
            value, fields = chosen[piece.key], draft.details[piece.key]
            if "rights" in fields and fields.get("set", True):
                self._consider(guild, piece, value, fields, staff, own, warnings)
            if value == NEW:
                needed.add("manage_roles" if piece.kind == ROLE else "manage_channels")
                if piece.access == STAFF and piece.kind == TEXT and \
                        fields["rights"]["members"].get("view", 0) >= 0:
                    warnings.append(f"Everybody can see #{piece.name}, and with it what is meant for staff.")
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
                # With its permissions set, the bot gets what it has on the server.
                changes = fields["set"] and fields["possible"]
                here = own if changes else channel.permissions_for(me)
                if missing := [nice(name) for name in piece.needs if not getattr(here, name)]:
                    blockers.append(f"The bot needs {', '.join(missing)} in #{channel.name}.")
                hidden = changes and fields["rights"]["members"].get("view", 0) < 0
                if fields["set"] and not fields["possible"]:
                    text = f"The bot needs View Channel and Manage Permissions in #{channel.name} to change who can " \
                           "do what there."
                    (blockers if fields["asked"] else warnings).append(text)
                if piece.access == STAFF and not hidden and channel.permissions_for(everyone).view_channel:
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
                  if piece.kind == TEXT and chosen[piece.key] == NEW
                  and draft.details[piece.key]["rights"]["members"].get("view", 0) == 0]
        opened = any(role.permissions.view_channel and not role.managed and not role.permissions.administrator
                     for role in guild.roles if not role.is_default())
        if public and place is None and not everyone.permissions.view_channel and not opened \
                and not any(piece.kind == WAIT and chosen[piece.key] != NONE for piece in pieces):
            warnings.append("Members cannot see new channels by default on this server. Afterwards, allow a role to "
                            "see the channels for members.")
        return blockers, warnings

    @staticmethod
    def _consider(guild, piece: Piece, value: str, fields: dict, staff, own, warnings: list[str]):
        """Point out permissions that do not work out."""
        rights, labels = fields["rights"], RIGHTS[piece.kind]
        name = piece.name if value == NEW else guild.get_channel(int(value)).name
        name = f"#{name}" if piece.kind == TEXT else name
        wanted = {bit for target, values in rights.items() if target != "staff" or staff is not None
                  for key, decided in values.items() if decided for bit in labels[key][1]}
        if missing := sorted(nice(bit) for bit in wanted if not getattr(own, bit)):
            warnings.append(f"The bot cannot decide about {', '.join(missing)} in {name}, because it does not have "
                            "that permission itself.")
        if piece.access == STAFF:
            return
        uses = {"view", *(("send",) if piece.access == WRITE and piece.kind == TEXT else ()),
                *(("connect",) if piece.kind == VOICE else ()), *piece.uses}
        let_in = [values for target, values in rights.items() if target not in ("members", "staff")]
        lost = [labels[key][0].lower() for key in labels if key in uses and rights["members"].get(key, 0) < 0
                and not any(values.get(key, 0) > 0 for values in let_in)]
        if lost:
            warnings.append(f"Members need this in {name} to take part, but you deny it: {', '.join(lost)}.")

    # ------------------------------------------------------------ permissions

    @staticmethod
    def _pairs(overwrites: dict) -> dict:
        return {target: tuple(side.value for side in overwrite.pair()) for target, overwrite in overwrites.items()}

    @staticmethod
    def _apply(guild, piece: Piece, rights: dict, pairs: dict, staff, waiting) -> dict:
        """What the operator decided, on top of the permissions in `pairs`."""
        pairs, everyone = dict(pairs), guild.default_role
        people = {"staff": staff, **{key: guild.get_role(int(key)) for key in rights if key.isdecimal()}}
        listed = [role.id for role in people.values() if role is not None]

        def change(target, allow: int = 0, deny: int = 0):
            old_allow, old_deny = pairs.get(target, (0, 0))
            pairs[target] = (old_allow & ~deny | allow, old_deny & ~allow | deny)

        for key, (_, names) in RIGHTS[piece.kind].items():
            value, mask = rights["members"].get(key, 0), bits(*names)
            if value > 0:
                change(waiting or everyone, allow=mask)
            elif value < 0:
                change(everyone, deny=mask)
                # Otherwise a role that had its own permission here would still have it. Staff and bots keep theirs.
                for target, (allow, deny) in list(pairs.items()):
                    if allow & mask and isinstance(target, discord.Role) and target.id not in listed \
                            and not target.is_default() and not target.managed \
                            and not any(getattr(target.permissions, power) for power in POWERS):
                        pairs[target] = (allow & ~mask, deny)
        for target, role in people.items():
            for key, value in rights[target].items() if role is not None else ():
                mask = bits(*RIGHTS[piece.kind][key][1])
                change(role, allow=mask if value > 0 else 0, deny=mask if value < 0 else 0)
        return pairs

    def _changes(self, guild, piece: Piece, channel, fields: dict, staff, waiting) -> list[tuple]:
        """How the permissions of an existing channel change: who, before, and after."""
        if not fields.get("set") or not fields["possible"]:
            return []
        before, me = self._pairs(channel.overwrites), guild.me
        after, own = self._apply(guild, piece, fields["rights"], before, staff, waiting), usable(me)
        if waiting is not None and fields["rights"]["members"].get("view", 0) >= 0 \
                and not channel.permissions_for(waiting).view_channel:
            allow, deny = after.get(waiting, (0, 0))
            after[waiting] = (allow | VIEW, deny & ~VIEW)
        here = channel.permissions_for(me)
        needed = bits(*piece.required)
        if not me.guild_permissions.administrator and (
                after != before or any(not getattr(here, name) for name in piece.required)):
            allow, deny = after.get(me, (0, 0))
            after[me] = (allow | needed, deny & ~needed)
        found = []
        for target, (allow, deny) in after.items():
            old = before.get(target, (0, 0))
            # Discord refuses changes to permissions the bot does not have.
            new = (old[0] & ~own | allow & own, old[1] & ~own | deny & own)
            if new != old:
                found.append((target, before.get(target), new))
        # The bot first, so that it does not lock itself out.
        return sorted(found, key=lambda change: change[0].id != me.id)

    @staticmethod
    def _say(guild, changes: list[tuple]) -> str:
        def listed(value: int) -> str:
            names = (name for name, has in discord.Permissions(value) if has)
            return ", ".join(nice("view_channel" if name == "read_messages" else name) for name in names)

        parts = []
        for target, before, (allow, deny) in changes:
            old_allow, old_deny = before or (0, 0)
            who = "The bot" if target.id == guild.me.id else \
                "@everyone" if target.id == guild.id else f"@{target.name}"
            said = [f"{word} {listed(value)}" for word, value in (
                ("allow", allow & ~old_allow), ("deny", deny & ~old_deny),
                ("no longer decide about", (old_allow | old_deny) & ~(allow | deny))) if value]
            parts.append(f"{who}: {'; '.join(said)}.")
        return " ".join(parts)

    async def _set_rights(self, guild, channel, changes: list[tuple], memory: dict):
        for target, before, after in changes:
            entry = next((entry for entry in memory["rights"]
                          if entry["channel"] == channel.id and entry["target"] == target.id), None)
            if entry is None:
                entry = {"channel": channel.id, "target": target.id, "before": before, "after": after}
                memory["rights"].append(entry)
            entry["after"] = after
            await self._remember(memory)
            with explain(f"change the permissions of {channel.name}"):
                await self._overwrite(channel, target, after, REASON)

    @staticmethod
    async def _overwrite(channel, target, pair, reason: str):
        overwrite = None if pair is None or not any(pair) else discord.PermissionOverwrite.from_pair(
            discord.Permissions(pair[0]), discord.Permissions(pair[1]))
        await channel.set_permissions(target, overwrite=overwrite, reason=reason)

    # --------------------------------------------------------------- checking

    async def check(self) -> dict:
        """Whether everything in use exists and has the right permissions. Nothing is changed."""
        guild, memory, config = self._connected(), await self._memory(), await self.settings.all()
        found: list[dict] = []
        fixes: dict[str, dict] = {}

        def add(level: str, text: str, piece: Piece | None = None, rights: dict | None = None):
            """With `piece`, setting the permissions of its channel helps. `rights` is what that needs besides."""
            if all(entry["text"] != text for entry in found):
                found.append({"level": level, "text": text})
                if piece is not None:
                    wanted = fixes.setdefault(piece.key, {"set": True, "rights": {}})["rights"]
                    for target, values in (rights or {}).items():
                        wanted.setdefault(target, {}).update(values)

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
                    rights = self._rights(guild, piece, {}, memory["details"].get(piece.key, {}).get("rights", {}))
                    self._check_channel(guild, piece, item, rights, items.get("staff"), waiting, add)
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
        for key, fix in fixes.items():
            # Kept as they were chosen, because what is sent replaces the list of roles.
            for target in memory["details"].get(key, {}).get("rights", {}):
                if target.isdecimal() and guild.get_role(int(target)) is not None:
                    fix["rights"].setdefault(target, {})
        return {"items": sorted(found, key=lambda entry: order[entry["level"]]),
                "choices": {key: str(items[key].id) for key in fixes}, "fixes": fixes}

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
    def _check_channel(guild, piece: Piece, channel, rights: dict, staff, waiting, add):
        everyone, name = guild.default_role, f"#{channel.name}"
        here, own, labels = channel.permissions_for(guild.me), guild.me.guild_permissions, RIGHTS[piece.kind]
        if missing := [need for need in piece.required if not getattr(here, need)]:
            able = here.view_channel and here.manage_roles and all(getattr(own, need) for need in missing)
            add("error", f"The bot needs {', '.join(map(nice, missing))} in {name}.", piece if able else None)
        for target, values in rights.items():
            role = staff if target == "staff" else guild.get_role(int(target)) if target.isdecimal() else None
            if role is None:
                continue
            theirs = channel.permissions_for(role)
            for key, value in values.items():
                able = all(getattr(theirs, bit) for bit in labels[key][1])
                if value > 0 and not able:
                    verb = "see" if key == "view" else f"{labels[key][0].lower()} in"
                    add("warning", f"@{role.name} cannot {verb} {name}.", piece)
                elif value < 0 and any(getattr(theirs, bit) for bit in labels[key][1]):
                    add("warning", f"@{role.name} can {labels[key][0].lower()} in {name}, which you do not want.",
                        piece)
        wanted = rights["members"]
        if piece.access == STAFF and wanted.get("view", 0) < 0:
            if channel.permissions_for(everyone).view_channel:
                add("error", f"Everybody can see {name}, but it is meant for staff. Take View Channel from @everyone.",
                    piece)
            return
        right = channel.permissions_for(waiting or everyone)
        if right.view_channel:
            for key, value in wanted.items():
                if value < 0 and key != "view" and any(getattr(right, bit) for bit in labels[key][1]):
                    if key == "send":
                        add("warning", f"Members can write in {name}. Take Send Messages from @everyone there to keep "
                                       "it tidy.", piece)
                    elif value != piece.defaults.get("members", {}).get(key, 0):
                        add("warning", f"Members can {labels[key][0].lower()} in {name}, which you do not want.", piece)
        if wanted.get("view", 0) < 0 or piece.access == STAFF:
            return
        # Where @everyone sees nothing by default, some other role lets members in.
        members = [waiting] if waiting is not None else [
            role for role in guild.roles
            if role.is_default() or not (role.managed or any(getattr(role.permissions, power) for power in POWERS))]
        found = [channel.permissions_for(role) for role in members]
        if not any(right.view_channel for right in found):
            add("warning", f"Members cannot see {name}.", piece if waiting is not None else None)
            return
        needed = {"connect"} if piece.kind == VOICE else {"send"} if piece.access == WRITE else set()
        for key in labels:
            if key in needed | set(piece.uses) and wanted.get(key, 0) >= 0 and not any(
                    right.view_channel and getattr(right, labels[key][1][0]) for right in found):
                verb = {"send": "write in", "connect": "join"}.get(key) or f"{labels[key][0].lower()} in"
                add("warning", f"Members cannot {verb} {name}.", piece, {"members": {key: 1}})

    # ---------------------------------------------------------------- running

    def _begin(self, kind: str):
        if self.stopping:
            raise AutoSetupError("The plugin is restarting. Try again in a moment.", 503)
        if self.progress["running"]:
            raise AutoSetupError("Auto Setup is already running. Wait until it is done.", 409)
        # Before anything is awaited, so that a second press cannot start another.
        self.progress = self._progress(kind, True)

    async def start(self, choices: dict, shown: str, details: dict | None = None) -> dict:
        """Carry out the plan the operator has seen, or refuse if it is not the same any more."""
        self._begin("setup")
        try:
            plan = await self.plan(choices, details)
            if plan["blockers"]:
                raise AutoSetupError(plan["blockers"][0], 409)
            if plan["plan"] != shown:
                raise AutoSetupError("The server has changed since you looked. Check the plan again.", 409)
            if not plan["steps"]:
                raise AutoSetupError("There is nothing left to set up.", 409)
            draft = await self._draft(self._connected(), await self._memory(), choices, details or {})
        except BaseException:
            self.progress["running"] = False
            raise
        self.task = asyncio.create_task(self._run(self._setup(draft)), name="auto-setup")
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

    async def _setup(self, draft: Draft):
        guild, memory = self._connected(), await self._memory()
        place, chosen = self._place(draft), {**draft.chosen}
        pieces = [piece for piece in draft.pieces if piece.key != PLACE or place == NEW]
        using = {piece.key: 0 if chosen[piece.key] in (NEW, NONE) else int(chosen[piece.key]) for piece in pieces}
        place = 0 if place in (NEW, NONE) else int(place)
        # Roles first, because channels refer to them, and categories before what is in them.
        order = {ROLE: 0, CATEGORY: 1}
        for piece in sorted(pieces, key=lambda piece: order.get(piece.kind, 2)):
            if chosen[piece.key] != NEW:
                continue
            self._doing(f"Creating {self._sign(piece.kind)}{piece.name}")
            item = await self._make(guild, piece, draft.details[piece.key], using, pieces, using.get(PLACE, 0) or place)
            using[piece.key] = item.id
            memory["created"].append({"key": piece.key, "kind": piece.kind, "id": item.id, "greeted": not piece.intro})
            await self._remember(memory)
            await self._announced(guild, piece.kind, item.id)

        staff = guild.get_role(using.get("staff", 0))
        waiting = guild.get_role(next((using[piece.key] for piece in pieces if piece.kind == WAIT), 0))
        for piece in pieces:
            fields = draft.details[piece.key]
            if "rights" in fields and fields.get("set", True):
                memory["details"][piece.key] = {"rights": fields["rights"]}
            elif "rights" in fields:
                memory["details"][piece.key] = {"keep": True}
            else:
                memory["details"].pop(piece.key, None)
            if chosen[piece.key] not in (NEW, NONE) and fields.get("set"):
                channel = guild.get_channel(int(chosen[piece.key]))
                self._doing(f"Setting the permissions of {channel.name}")
                await self._set_rights(
                    guild, channel, self._changes(guild, piece, channel, fields, staff, waiting), memory)

        pieces = [piece for piece in pieces if piece.key != PLACE]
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

    async def _make(self, guild, piece: Piece, fields: dict, using: dict, pieces: list[Piece], place: int):
        with explain(f"create {self._sign(piece.kind)}{piece.name}"):
            if piece.kind == ROLE:
                return await guild.create_role(
                    name=piece.name, permissions=discord.Permissions.none(), mentionable=fields["mentionable"],
                    hoist=fields["hoist"], colour=discord.Colour(int(fields["colour"][1:] or "0", 16)), reason=REASON)
            if piece.kind == CATEGORY:
                return await guild.create_category(piece.name, reason=REASON)
            category = self._find(guild, CATEGORY, using[piece.inside] if piece.inside else place)
            waiting = next((using[other.key] for other in pieces if other.kind == WAIT), 0)
            rules = self._overwrites(guild, piece, fields["rights"], category, guild.get_role(using.get("staff", 0)),
                                     guild.get_role(waiting))
            if piece.kind == VOICE:
                return await guild.create_voice_channel(
                    piece.name, category=category, overwrites=rules, reason=REASON)
            return await guild.create_text_channel(
                piece.name, category=category, overwrites=rules, topic=piece.topic or None,
                slowmode_delay=fields["slow"], reason=REASON)

    def _overwrites(self, guild, piece: Piece, rights: dict, category, staff, waiting) -> dict:
        """The permissions of a new channel. Discord does not take over those of the category by itself."""
        own, everyone, pairs = usable(guild.me), guild.default_role, {}
        # Not in one for staff: a role that the category lets in would see what is not meant for it.
        if piece.access != STAFF and category is not None:
            pairs = {target: pair for target, pair in self._pairs(category.overwrites).items()
                     if target.id != guild.me.id}
        pairs = self._apply(guild, piece, rights, pairs, staff, waiting)
        if rights["members"].get("view", 0) == 0 and waiting is not None \
                and not everyone.permissions.view_channel and not waiting.permissions.view_channel:
            allow, deny = pairs.get(waiting, (0, 0))
            pairs[waiting] = (allow | VIEW, deny & ~VIEW)
        pairs[guild.me] = (FOR_BOT_VOICE if piece.kind == VOICE else FOR_BOT, 0)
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
        if guild is None or not self._happened(memory):
            return None
        labels = {setting.key: setting.label for setting in self.settings.schema}
        return {
            "created": [name for entry in memory["created"] if (name := self._name(guild, entry))],
            "settings": [labels[key] for key in memory["settings"] if key in labels],
            "permissions": list(dict.fromkeys(
                f"#{channel.name}" for entry in memory["rights"] if (channel := guild.get_channel(entry["channel"])))),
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
        self._doing("Putting the permissions back")
        # The bot's own last, so that it can still change the others.
        for entry in sorted(memory["rights"], key=lambda entry: entry["target"] == guild.me.id):
            await self._restore(guild, entry, notes)
            memory["rights"].remove(entry)
            await self._remember(memory)
        ours = {entry["id"] for entry in memory["created"]}
        for entry in reversed(memory["created"][:]):
            if delete:
                self._doing("Deleting what was created")
                await self._delete(guild, entry, ours, notes)
            memory["created"].remove(entry)
            await self._remember(memory)

    async def _restore(self, guild, entry: dict, notes: list[str]):
        channel = guild.get_channel(entry["channel"])
        target = guild.me if entry["target"] == guild.me.id else guild.get_role(entry["target"])
        if channel is None or target is None:
            return
        now = self._pairs(channel.overwrites).get(target, (0, 0))
        if now != tuple(entry["after"]):
            note = f"The permissions of #{channel.name} stay as they are where somebody changed them since."
            if note not in notes:
                notes.append(note)
            return
        with explain(f"change the permissions of {channel.name}"):
            try:
                await self._overwrite(channel, target, entry["before"], UNDO_REASON)
            except discord.NotFound:
                pass    # Already gone.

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

    @staticmethod
    def _details(body: dict) -> dict:
        details = body.get("details", {})
        if not isinstance(details, dict) or any(not isinstance(value, dict) for value in details.values()):
            raise AutoSetupError("'details' must be a JSON object with an object for each part.")
        return details

    async def _get(self, request) -> dict:
        return await self.status()

    async def _plan(self, request) -> dict:
        body = await self._read(request)
        return await self.plan(self._choices(body), self._details(body))

    async def _check_now(self, request) -> dict:
        return await self.check()

    async def _start(self, request) -> dict:
        body = await self._read(request)
        if not isinstance(body.get("plan"), str):
            raise AutoSetupError("Look at the plan before you start the setup.")
        return await self.start(self._choices(body), body["plan"], self._details(body))

    async def _start_undo(self, request) -> dict:
        delete = (await self._read(request)).get("delete", False)
        if type(delete) is not bool:
            raise AutoSetupError("'delete' must be true or false.")
        return await self.start_undo(delete)
