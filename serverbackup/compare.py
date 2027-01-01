"""What differs between a backup and the server as it is now. Works on plain data and never talks to Discord."""

from dataclasses import dataclass, field

import discord

from .snapshot import CATEGORY, NEWS, OPTIONS, POSTS, TEXT

DELETED, CHANGED = "deleted", "changed"
ROLE, CHANNEL, HOLDERS = "role", "channel", "holders"
MANAGE_ROLES = discord.Permissions(manage_roles=True).value
ADMINISTRATOR = discord.Permissions(administrator=True).value
# Roles with any of these are not handed out again unless somebody asks for it.
POWER = discord.Permissions(
    administrator=True, manage_guild=True, manage_roles=True, manage_channels=True, manage_webhooks=True,
    manage_messages=True, manage_threads=True, manage_nicknames=True, manage_events=True, manage_expressions=True,
    ban_members=True, kick_members=True, moderate_members=True, move_members=True, mute_members=True,
    deafen_members=True, mention_everyone=True,
).value
LABELS = {
    "nsfw": "Age-restricted", "slowmode_delay": "Slow mode", "default_auto_archive_duration": "Threads close after",
    "default_thread_slowmode_delay": "Slow mode in threads", "bitrate": "Bitrate", "user_limit": "User limit",
    "rtc_region": "Region", "video_quality_mode": "Video quality", "topic": "Topic",
}


@dataclass(frozen=True)
class Reach:
    """What the bot can do."""

    role_bits: int        # Permissions it can give a role.
    rule_bits: int        # Permissions it can use in a channel's rules.
    below: frozenset      # Roles under its own.
    me: int

    @classmethod
    def of(cls, guild) -> "Reach":
        permissions, top = guild.me.guild_permissions, guild.me.top_role
        bits = permissions.value
        return cls(
            role_bits=-1 if permissions.administrator else bits,
            rule_bits=-1 if permissions.administrator else bits & ~MANAGE_ROLES,
            below=frozenset(role.id for role in guild.roles if role < top or role.is_default()), me=guild.me.id,
        )


@dataclass
class Item:
    """One thing that can be restored."""

    key: str
    type: str
    state: str
    saved: dict
    now_id: int = 0                                         # What it is now, unless it was deleted.
    changes: list[tuple[str, str]] = field(default_factory=list)   # The field and what to tell people.
    notes: list[str] = field(default_factory=list)
    blocked: str = ""                                       # Why it cannot be restored.
    selected: bool = False
    members: list[int] = field(default_factory=list)        # Who gets the role back.
    follow: list[int] = field(default_factory=list)         # Saved IDs of channels that deleting this changed too.
    powerful: bool = False

    @property
    def steps(self) -> int:
        return len(self.members) if self.type == HOLDERS else 1 + len(self.follow)


def names_of(bits: int) -> str:
    return ", ".join(name.replace("read_messages", "view_channel").replace("guild", "server").replace("_", " ").title()
                     for name, on in discord.Permissions(bits & (2**63 - 1)) if on) or "a newer permission"


def _shift(before: int, after: int) -> str:
    """Such as 'gets Ban Members back, loses Administrator', for going from `before` to `after`."""
    gains, losses = after & ~before, before & ~after
    return ", ".join(([f"gets {names_of(gains)} back"] if gains else []) + ([f"loses {names_of(losses)}"]
                                                                        if losses else []))


def _shown(name: str, value) -> str:
    if name == "nsfw":
        return "yes" if value else "no"
    if name == "bitrate":
        return f"{value // 1000} kbps" if value else "normal"
    if name == "default_auto_archive_duration":
        return f"{value // 60} hours" if value else "normal"
    if name in ("slowmode_delay", "default_thread_slowmode_delay"):
        return f"{value} seconds" if value else "off"
    if name == "user_limit":
        return str(value) if value else "none"
    return str(value or "automatic")


class Comparison:
    def __init__(self, saved: dict, live: dict, moved: dict[int, int], reach: Reach | None = None,
                 people: dict | None = None, since: float = 0, skip=frozenset()):
        """`moved` maps restored IDs to the new ones, `since` is when the backup was last right."""
        self.moved, self.reach, self.people, self.since = moved, reach, people or {}, since
        self.saved_roles = {role["id"]: role for role in saved["roles"]}
        self.saved_channels = {channel["id"]: channel for channel in saved["channels"] if channel["id"] not in skip}
        self.roles = {role["id"]: role for role in live["roles"]}
        self.channels = {channel["id"]: channel for channel in live["channels"]}
        self.known = {self.now(one) for one in (*self.saved_roles, *self.saved_channels)}
        self.items = [*self._role_items(), *self._channel_items()]

    def now(self, old_id: int) -> int:
        return self.moved.get(old_id, old_id)

    def gone(self, saved: dict, among: dict) -> bool:
        return self.now(saved["id"]) not in among

    @property
    def deleted(self) -> int:
        """Without roles that belong to bots, which come and go with them."""
        return sum(item.state == DELETED and item.type != HOLDERS and not item.saved.get("managed")
                   for item in self.items)

    @property
    def added(self) -> list[dict]:
        """Made since the backup. Nothing ever happens to these."""
        return [one for one in (*self.roles.values(), *self.channels.values()) if one["id"] not in self.known]

    def _twin(self, saved: dict, among: dict) -> bool:
        """Whether something new has the same name, probably because somebody made it again by hand."""
        def kind(one):
            return TEXT if one.get("kind") == NEWS else one.get("kind")

        return any(one["id"] not in self.known and one["name"].casefold() == saved["name"].casefold()
                   and kind(one) == kind(saved) for one in among.values())

    # ------------------------------------------------------------------ roles

    def _role_items(self):
        for saved in reversed(self.saved_roles.values()):
            if self.gone(saved, self.roles):
                if not saved["default"]:
                    yield from self._deleted_role(saved)
                continue
            live = self.roles[self.now(saved["id"])]
            blocked = "" if self.reach is None or live["id"] in self.reach.below else (
                "This role is above the bot's own. Drag the bot's role higher in Server Settings > Roles.")
            if changes := self._role_changes(saved, live):
                yield Item(f"{ROLE}:{saved['id']}", ROLE, CHANGED, saved, live["id"], changes, blocked=blocked)
            if members := self._without(saved, live["id"]):
                yield Item(f"{HOLDERS}:{saved['id']}", HOLDERS, CHANGED, saved, live["id"], blocked=blocked,
                           members=members, powerful=bool((saved["permissions"] | live["permissions"]) & POWER))

    def _deleted_role(self, saved: dict):
        item = Item(f"{ROLE}:{saved['id']}", ROLE, DELETED, saved, powerful=bool(saved["permissions"] & POWER))
        if saved["managed"]:
            item.blocked = "It belongs to a bot or to boosts, so only Discord can make it again."
            yield item
            return
        item.follow = [channel["id"] for channel in self.saved_channels.values()
                       if not self.gone(channel, self.channels)
                       and any(is_role and target == saved["id"] for is_role, target, *_ in channel["rules"])]
        item.selected = not self._twin(saved, self.roles)
        if not item.selected:
            item.notes.append("There is a new role with this name. Restoring makes a second one.")
        if self.reach and (lacking := saved["permissions"] & ~self.reach.role_bits):
            item.notes.append(f"Comes back without {names_of(lacking)}, because the bot does not have that itself.")
        yield item
        if members := self._without(saved, 0):
            yield Item(f"{HOLDERS}:{saved['id']}", HOLDERS, DELETED, saved, members=members, powerful=item.powerful,
                       selected=item.selected and not item.powerful)

    def _without(self, saved: dict, now_id: int) -> list[int]:
        """Members who had the role and do not have it now.

        Whoever left and joined again since is left out. They are treated as
        new, so that nobody gets around Verifier this way.
        """
        return [member_id for member_id in saved["members"] if member_id in self.people
                and self.people[member_id][0] <= self.since and now_id not in self.people[member_id][1]]

    def _role_changes(self, saved: dict, live: dict) -> list[tuple[str, str]]:
        changes = []
        if saved["permissions"] != live["permissions"]:
            changes.append(("permissions", f"Permissions: {_shift(live['permissions'], saved['permissions'])}"))
        if saved["default"]:
            return changes
        # Discord names and colours the roles of bots itself.
        if not saved["managed"] and saved["name"] != live["name"]:
            changes.append(("name", f"Name: {live['name']} → {saved['name']}"))
        if saved["colours"] != live["colours"]:
            changes.append(("colours", "Colour"))
        for name, label in (("hoist", "Shown separately"), ("mentionable", "Everyone can mention it")):
            if saved[name] != live[name]:
                changes.append((name, f"{label}: {'yes' if saved[name] else 'no'}"))
        return changes

    # --------------------------------------------------------------- channels

    def _channel_items(self):
        for saved in self.saved_channels.values():
            key = f"{CHANNEL}:{saved['id']}"
            if self.gone(saved, self.channels):
                yield self._deleted_channel(key, saved)
            else:
                live = self.channels[self.now(saved["id"])]
                if changes := self._channel_changes(saved, live):
                    item = Item(key, CHANNEL, CHANGED, saved, live["id"], changes)
                    if any(name == "rules" for name, _ in changes):
                        item.blocked = self._too_open(saved)
                    yield item

    def _deleted_channel(self, key: str, saved: dict) -> Item:
        item = Item(key, CHANNEL, DELETED, saved, blocked=self._too_open(saved))
        if saved["kind"] == CATEGORY:
            item.follow = [
                one["id"] for one in self.saved_channels.values() if one["parent"] == saved["id"]
                and not self.gone(one, self.channels) and not self.channels[self.now(one["id"])]["parent"]
            ]
        twin = self._twin(saved, self.channels)
        item.selected = not twin and not item.blocked
        if twin:
            item.notes.append("There is a new one with this name. Restoring makes a second one.")
        if self.reach:
            allowed = 0
            for *_, allow, _ in saved["rules"]:
                allowed |= allow
            if lacking := allowed & ~self.reach.rule_bits:
                item.notes.append(f"Comes back without rules that allow {names_of(lacking)}, because the bot "
                                  "does not have that itself.")
        return item

    def _too_open(self, saved: dict) -> str:
        """Discord refuses rules about permissions that the bot lacks. Without a ban in them, more people get in."""
        if self.reach is None:
            return ""
        denied = 0
        for is_role, target, _, deny in saved["rules"]:
            if target != self.reach.me and not (is_role and self.saved_roles.get(target, {}).get("managed")
                                                and self.now(target) not in self.roles):
                denied |= deny
        lacking = denied & ~self.reach.rule_bits
        return (f"It denies {names_of(lacking)}, which the bot does not have itself. Discord would not let it set "
                "that, and the channel would be more open than before. Give the bot Administrator.") if lacking else ""

    def _channel_changes(self, saved: dict, live: dict) -> list[tuple[str, str]]:
        changes = []
        if saved["name"] != live["name"]:
            changes.append(("name", f"Name: {live['name']} → {saved['name']}"))
        parent = self.saved_channels.get(saved["parent"])
        lost = parent is not None and self.gone(parent, self.channels)
        # A channel whose category was deleted returns together with the category.
        if not lost and live["parent"] != self.now(saved["parent"]):
            before = self.channels.get(live["parent"], {"name": "none"})["name"]
            changes.append(("parent", f"Category: {before} → {parent['name'] if parent else 'none'}"))
        for name in OPTIONS[saved["kind"]] if live["kind"] == saved["kind"] else ():
            if saved.get(name) != live.get(name):
                text = LABELS[name] if name == "topic" else \
                    f"{LABELS[name]}: {_shown(name, live.get(name))} → {_shown(name, saved.get(name))}"
                changes.append((name, text))
        if differing := self._rule_changes(saved, live):
            changes.append(("rules", "Permissions for " + ", ".join(differing)))
        return changes

    def _rule_changes(self, saved: dict, live: dict) -> list[str]:
        me = self.reach.me if self.reach else 0
        then = {(is_role, self.now(target)): (allow, deny) for is_role, target, allow, deny in saved["rules"]
                if target != me and (not is_role or self.now(target) in self.roles) and (allow or deny)}
        now = {(is_role, target): (allow, deny) for is_role, target, allow, deny in live["rules"]
               if target != me and (allow or deny)}
        found, single = [], 0
        for key in [*then, *(key for key in now if key not in then)]:
            if then.get(key) == now.get(key):
                continue
            if key[0] and key[1] in self.roles:
                name = self.roles[key[1]]["name"]
                found.append(name if name.startswith("@") else f"@{name}")
            else:
                single += 1
        if single:
            found.append("1 member" if single == 1 else f"{single} members")
        return found


def describe(item: Item, parents: dict[int, dict]) -> dict:
    """For the page."""
    saved = item.saved
    parent = parents.get(saved.get("parent", 0))
    notes = list(item.notes)
    if item.follow:
        number = "1 channel" if len(item.follow) == 1 else f"{len(item.follow)} channels"
        notes.append(f"{number} go{'es' if len(item.follow) == 1 else ''} back into it." if item.type == CHANNEL
                     else f"Its permissions in {number} come back too.")
    return {
        "key": item.key, "type": item.type, "state": item.state, "name": saved["name"],
        "kind": saved.get("kind", "role"), "group": parent["name"] if parent else "",
        "role": str(saved["id"]) if item.type == HOLDERS else "", "changes": [text for _, text in item.changes],
        "notes": notes, "blocked": item.blocked, "selected": item.selected, "powerful": item.powerful,
        "members": len(item.members), "colour": saved["colours"][0] if "colours" in saved else 0,
        "posts": saved.get("kind") in POSTS,
    }
