"""Who can take part: what a giveaway asks for, and what a member is missing."""

from dataclasses import dataclass, field

DAY = 86400


def many(number: int, one: str, more: str | None = None) -> str:
    return f"{number:,} {one if number == 1 else more or one + 's'}"


def mention(role_id) -> str:
    return f"<@&{role_id}>"


def describe(spec: dict, show=mention) -> list[str]:
    """The requirements, for the giveaway's message."""
    lines = []
    if spec["roles"]:
        names = ", ".join(show(role) for role in spec["roles"])
        how = "" if len(spec["roles"]) == 1 else "All of: " if spec["roles_mode"] == "all" else "One of: "
        lines.append(f"{how}{names}")
    if spec["level"]:
        lines.append(f"Level {spec['level']} or higher")
    if spec["invites"]:
        lines.append(f"At least {many(spec['invites'], 'invite')}")
    if spec["member_days"]:
        lines.append(f"On this server for at least {many(spec['member_days'], 'day')}")
    if spec["account_days"]:
        lines.append(f"A Discord account that is at least {many(spec['account_days'], 'day')} old")
    if spec["blocked"]:
        lines.append(f"Not for {', '.join(show(role) for role in spec['blocked'])}")
    return lines


@dataclass
class Facts:
    """What is known besides the member. Levels and invites are None when they cannot be checked."""

    now: float
    need_role_id: int = 0                      # The role that every giveaway needs, from the settings.
    levels: dict[int, int] | None = None
    invites: dict[int, int] | None = None
    roles: set[int] | None = field(default=None)   # In a draw: the roles that still exist.


def unmet(member, spec: dict, facts: Facts, show=mention) -> list[str]:
    """Everything that is missing, for the member and for staff. Empty if the member can take part."""
    found, own = [], {role.id for role in member.roles}

    def exists(role_id: int) -> bool:
        # Members had a role when they entered. Deleting it must not cost them the prize.
        return facts.roles is None or role_id in facts.roles

    def names(roles) -> str:
        return ", ".join(show(role) for role in roles)

    if member.pending:
        found.append("The server's rules in Discord are not accepted yet")
    if facts.need_role_id and facts.need_role_id not in own and exists(facts.need_role_id):
        found.append(f"Missing role: {show(facts.need_role_id)}")
    needed = [role for role in map(int, spec["roles"]) if exists(role)]
    missing = [role for role in needed if role not in own]
    if spec["roles_mode"] == "all" and missing:
        found.append(f"Missing {'role' if len(missing) == 1 else 'roles'}: {names(missing)}")
    elif needed and len(missing) == len(needed):
        found.append(f"Missing {'role' if len(needed) == 1 else 'one of the roles'}: {names(needed)}")
    if blocked := [role for role in map(int, spec["blocked"]) if role in own]:
        found.append(f"Not for members with the role {show(blocked[0])}")
    if spec["level"] and facts.levels is not None and (level := facts.levels.get(member.id, 0)) < spec["level"]:
        found.append(f"Level {level} of {spec['level']}")
    if spec["invites"] and facts.invites is not None and (have := facts.invites.get(member.id, 0)) < spec["invites"]:
        found.append(f"{have:,} of {many(spec['invites'], 'invite')}")
    joined = member.joined_at.timestamp() if member.joined_at else facts.now
    if (here := max(0, facts.now - joined)) < spec["member_days"] * DAY:
        found.append(f"On this server for {int(here // DAY)} of {many(spec['member_days'], 'day')}")
    if (age := max(0, facts.now - member.created_at.timestamp())) < spec["account_days"] * DAY:
        found.append(f"The Discord account is {int(age // DAY)} of {many(spec['account_days'], 'day')} old")
    return found
