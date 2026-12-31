"""Doppler's official Moderation Essentials has commands with the same names.

Discord allows each name once. If this plugin simply took them, the official one would fail
to start, and leave parts of itself behind. So this plugin lets it go first: it leaves out the
commands that are taken, keeps its filters running and tells staff what to do.
"""

RIVAL = "moderation"
RIVAL_COMMANDS = frozenset({"kick", "ban", "unban", "mute", "unmute", "warn"})


async def rival_name(bot) -> str | None:
    """The name of the official plugin, if it is installed and turned on."""
    manifest = bot.plugins.manifests.get(RIVAL)
    if manifest is None or not await bot.plugins.is_enabled(RIVAL):
        return None
    return manifest.name


async def taken(bot, names) -> set[str]:
    """Commands that this plugin must leave to others. Call it before registering any."""
    # On a normal start this plugin loads first, so the other one has no commands yet.
    reserved = RIVAL_COMMANDS if await rival_name(bot) else frozenset()
    return {name for name in names if name in reserved or bot.tree.get_command(name) is not None}


async def notice(bot, missing: set[str]) -> str | None:
    """What staff have to do, or None when every command is there."""
    rival = await rival_name(bot)
    commands = ", ".join(f"/{name}" for name in sorted(missing))
    if missing and rival:
        return (
            f"{rival} is turned on and has commands with the same names, so {commands} are not from this plugin. "
            f"Under Plugins, turn {rival} off, then press Reload on this plugin."
        )
    if missing:
        return f"Another plugin had {commands} when this one started. Turn it off if it is still on, then press " \
               "Reload on this plugin under Plugins."
    if rival:
        return f"{rival} is turned on too, but it cannot start next to this plugin, because both have the same " \
               "commands. Turn it off under Plugins, and restart Doppler if messages are logged twice."
    return None
