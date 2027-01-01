"""Who can see and join a temporary channel.

Each channel starts with the rules of the place it was made from, kept as they
were. Locking, hiding, allowing and blocking are laid on top, so undoing them
never opens a channel further than that place.
"""

from dataclasses import astuple, dataclass

import discord

VIEW = discord.Permissions(view_channel=True).value
CONNECT = discord.Permissions(connect=True).value
SPEAK = discord.Permissions(speak=True).value
ENTER = VIEW | CONNECT
# Discord only lets administrators hand this out.
MANAGE_ROLES = discord.Permissions(manage_roles=True).value
BOT = discord.Permissions(
    view_channel=True, connect=True, manage_channels=True, move_members=True, send_messages=True, embed_links=True,
    read_message_history=True,
).value


@dataclass(frozen=True)
class Rule:
    is_role: bool
    id: int
    allow: int
    deny: int

    def pack(self) -> list[int]:
        return [int(value) for value in astuple(self)]


def unpack(rows: list[list[int]]) -> tuple[Rule, ...]:
    return tuple(Rule(bool(is_role), *rest) for is_role, *rest in rows)


def usable_bits(me) -> int:
    """The permissions the bot may put into a channel's rules: those it has itself."""
    permissions = me.guild_permissions
    return permissions.value if permissions.administrator else permissions.value & ~MANAGE_ROLES


def rules_of(place) -> tuple[Rule, ...]:
    """The rules of a channel or category. The bot's own are left out, because it gets new ones."""
    rules = []
    for target, overwrite in place.overwrites.items() if place else ():
        if target.id == place.guild.me.id:
            continue
        allow, deny = overwrite.pair()
        # Somebody who is not cached arrives as an Object that knows its type.
        is_role = isinstance(target, discord.Role) or getattr(target, "type", None) is discord.Role
        rules.append(Rule(is_role, target.id, allow.value, deny.value))
    return tuple(rules)


def keep(rules: tuple[Rule, ...], bits: int) -> tuple[Rule, ...]:
    return tuple(Rule(rule.is_role, rule.id, rule.allow & bits, rule.deny & bits) for rule in rules)


def lost(rules: tuple[Rule, ...], bits: int) -> list[str]:
    """Permissions in these rules that the bot cannot copy. Manage Permissions is never copied."""
    used = 0
    for rule in rules:
        used |= rule.allow | rule.deny
    missing = discord.Permissions(used & ~bits & ~MANAGE_ROLES)
    return [name.replace("_", " ").replace("guild", "server").title() for name, on in missing if on]


def can_enter(guild, permissions: discord.Permissions, rules, role_ids=(), user_id: int = 0) -> bool:
    """Discord's own calculation, with rules that may no longer be those of an existing channel."""
    if permissions.administrator:
        return True
    value = permissions.value
    allow = deny = 0
    own = None
    for rule in rules:
        if rule.is_role and rule.id == guild.id:
            value = value & ~rule.deny | rule.allow
        elif rule.is_role and rule.id in role_ids:
            allow, deny = allow | rule.allow, deny | rule.deny
        elif not rule.is_role and rule.id == user_id:
            own = rule
    value = value & ~deny | allow
    if own:
        value = value & ~own.deny | own.allow
    return value & ENTER == ENTER


def member_can_enter(member, rules) -> bool:
    role_ids = {role.id for role in member.roles}
    return can_enter(member.guild, member.guild_permissions, rules, role_ids, member.id)


def overwrites(guild, room, staff_role_id: int) -> dict:
    """Everything to send to Discord for a channel."""
    closed = (CONNECT if room.locked else 0) | (VIEW if room.hidden else 0)
    wanted: dict[tuple[bool, int], list[int]] = {(r.is_role, r.id): [r.allow, r.deny] for r in room.rules}
    if closed:
        for (is_role, _), pair in wanted.items():
            if is_role:
                pair[0] &= ~closed
        wanted.setdefault((True, guild.id), [0, 0])[1] |= closed

    def let_in(key, bits=ENTER):
        pair = wanted.setdefault(key, [0, 0])
        pair[0], pair[1] = pair[0] | bits, pair[1] & ~bits

    for user_id in (*room.allowed, *room.guests):
        let_in((False, user_id))
    for user_id in room.blocked:
        pair = wanted.setdefault((False, user_id), [0, 0])
        pair[0], pair[1] = pair[0] & ~ENTER, pair[1] | ENTER
    let_in((False, room.owner_id))
    if staff_role_id:
        let_in((True, staff_role_id))
    let_in((False, guild.me.id), BOT & usable_bits(guild.me))

    result = {}
    for (is_role, target_id), (allow, deny) in wanted.items():
        target = guild.get_role(target_id) if is_role else guild.get_member(target_id)
        if not is_role and target_id == guild.me.id:
            target = guild.me
        if target is not None and (allow or deny):
            result[target] = discord.PermissionOverwrite.from_pair(
                discord.Permissions(allow), discord.Permissions(deny)
            )
    return result
