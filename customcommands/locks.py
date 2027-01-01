"""Locking channels, so that members can read but not write, and putting everything back later.

Denying @everyone is not enough: a role that the channel explicitly allows to write would still do so.
"""

import discord

from .errors import CommandError


class Halfway(CommandError):
    """Discord refused both a change and taking back the ones before it."""


WRITING = ("send_messages", "send_messages_in_threads", "create_public_threads", "create_private_threads")


def _is_staff(target) -> bool:
    if not isinstance(target, discord.Role):
        return bool(getattr(target, "bot", False))
    permissions = target.permissions
    return permissions.administrator or permissions.manage_messages or permissions.manage_channels


def _rule(target, overwrite, after: dict) -> dict:
    return {"id": target.id, "role": isinstance(target, discord.Role),
            "before": {name: getattr(overwrite, name) for name in after}, "after": after}


def plan(channel: discord.TextChannel) -> list[dict]:
    """What to change, in this order. Empty when members cannot write here anyway."""
    guild, rules = channel.guild, []
    mine = guild.me.guild_permissions
    # Discord does not let a bot change permissions that it does not have itself.
    names = [name for name in WRITING if getattr(mine, name)]
    overwrites = channel.overwrites
    for target, overwrite in overwrites.items():
        # Somebody who is not cached arrives as a plain Object, which discord.py cannot change.
        if target.id in (guild.id, guild.me.id) or not isinstance(target, discord.Role | discord.Member) \
                or _is_staff(target):
            continue
        if allowed := [name for name in names if getattr(overwrite, name) is True]:
            rules.append(_rule(target, overwrite, dict.fromkeys(allowed)))
    everyone = overwrites.get(guild.default_role) or discord.PermissionOverwrite()
    if closing := [name for name in names if getattr(everyone, name) is not False]:
        rules.append(_rule(guild.default_role, everyone, dict.fromkeys(closing, False)))
    if everyone.send_messages is False and all("send_messages" not in rule["after"] for rule in rules):
        return []
    if rules and not mine.administrator:
        # Otherwise the bot would lock itself out, and other plugins could not post here.
        own = overwrites.get(guild.me) or discord.PermissionOverwrite()
        if own.send_messages is not True:
            rules.insert(0, _rule(guild.me, own, {"send_messages": True}))
    return rules


def _target(guild: discord.Guild, rule: dict):
    return guild.get_role(rule["id"]) if rule["role"] else guild.get_member(rule["id"])


async def _set(channel, rule: dict, wanted: dict, expected: dict | None, reason: str):
    """Change one role or member. With `expected`, leave alone what somebody changed in the meantime."""
    if (target := _target(channel.guild, rule)) is None:
        return
    overwrite = channel.overwrites.get(target) or discord.PermissionOverwrite()
    changes = {name: value for name, value in wanted.items()
               if getattr(overwrite, name) is not value
               and (expected is None or getattr(overwrite, name) is expected[name])}
    if changes:
        overwrite.update(**changes)
        await channel.set_permissions(target, overwrite=None if overwrite.is_empty() else overwrite, reason=reason)


async def apply(channel, rules: list[dict], reason: str):
    """All of it or nothing."""
    done = []
    try:
        for rule in rules:
            done.append(rule)
            await _set(channel, rule, rule["after"], None, reason)
    except (discord.HTTPException, OSError, TimeoutError) as error:
        try:
            # channel.overwrites may not have caught up yet, so this does not compare.
            for rule in reversed(done):
                if (target := _target(channel.guild, rule)) is not None:
                    overwrite = channel.overwrites.get(target) or discord.PermissionOverwrite()
                    overwrite.update(**rule["before"])
                    await channel.set_permissions(
                        target, overwrite=None if overwrite.is_empty() else overwrite, reason=reason
                    )
        except (discord.HTTPException, OSError, TimeoutError):
            raise Halfway(
                f"Discord stopped halfway. Use `/unlock` in {channel.mention} in a moment to put everything back.", 502
            ) from error
        raise _explained(channel, error) from error


async def undo(channel, rules: list[dict], reason: str):
    try:
        for rule in reversed(rules):
            await _set(channel, rule, rule["before"], rule["after"], reason)
    except (discord.HTTPException, OSError, TimeoutError) as error:
        raise _explained(channel, error) from error


def _explained(channel, error: Exception) -> CommandError:
    if isinstance(error, discord.Forbidden):
        return CommandError(f"Discord does not let the bot change the permissions of {channel.mention}. "
                            "It needs Manage Roles there.", 403)
    return CommandError("Discord reported an error. Try again in a moment.", 502)
