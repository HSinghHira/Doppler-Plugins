"""What the plugin writes in Discord."""

import discord

PREFIX = "serverguard:"
RED, GREEN = discord.Colour(0xED4245), discord.Colour(0x57F287)
# The setting that holds the limit, and how one and several are called.
ACTS = {
    "channels_deleted": ("channel deleted", "channels deleted"),
    "roles_deleted": ("role deleted", "roles deleted"),
    "bans": ("member banned", "members banned"),
    "kicks": ("member kicked", "members kicked"),
    "channels_created": ("channel created", "channels created"),
    "webhooks_created": ("webhook created", "webhooks created"),
}
SHOWN = 15


def plain(text, most: int = 100) -> str:
    """Text from people, without formatting, links or mentions."""
    text = " ".join(str(text).split())
    text = text if len(text) <= most else f"{text[:most - 1]}…"
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text)).replace("://", ":\u200b//")


def summary(counts: dict) -> str:
    """Such as "4 channels deleted, 1 role deleted"."""
    return ", ".join(f"{number} {ACTS[key][number != 1]}" for key, number in counts.items() if key in ACTS)


def outcome(incident: dict) -> str:
    """What was done about it, in one sentence."""
    until = f" until <t:{incident['ends_at']}:f>" if incident["ends_at"] else ""
    return {
        "pause": "Staff roles taken away" + (f", and timed out{until}" if until else "") + ".",
        "timeout": f"Timed out{until}.",
        "softban": "Removed from the server. They can come back with a new invite.",
        "ban": "Banned.",
        "none": "Nothing was done to the account.",
    }[incident["measure"]]


def alert(incident: dict) -> discord.Embed:
    details, staff = incident["details"], incident["kind"] == "staff"
    who = f"<@{incident['user_id']}> ({plain(incident['user_name'])})"
    released = bool(incident["released_by"])
    if staff:
        stopped = incident["measure"] == "pause"
        embed = discord.Embed(
            title="🚨 Staff account stopped" if stopped else "🚨 Unusual staff activity",
            description=f"{who}: {summary(details.get('counts', {}))}.", colour=GREEN if released else RED)
        if items := details.get("items"):
            lines = ", ".join(plain(item, 60) for item in items[:SHOWN])
            total = sum(details["counts"].values())
            embed.add_field(name="What", value=lines + (", …" if total > SHOWN else ""), inline=False)
    else:
        embed = discord.Embed(
            title="🪤 Caught in the trap channel", description=f"{who} wrote in the trap channel.",
            colour=GREEN if released else RED)
        if text := details.get("text"):
            # A code block, so that nobody can press a link in it.
            embed.add_field(name="Their message", value=f"```\n{text.replace('`', 'ˋ')}\n```", inline=False)
        if deleted := details.get("deleted"):
            embed.add_field(name="Messages deleted", value=str(deleted))
    embed.add_field(name="Done", value=outcome(incident), inline=False)
    if incident["problem"]:
        embed.add_field(name="⚠️ Needs your attention", value=plain(incident["problem"], 900), inline=False)
    if released:
        embed.add_field(name="✅ Released", value=f"By {plain(incident['released_by'])}", inline=False)
    return embed.set_footer(text=f"#{incident['id']} · ID: {incident['user_id']}")


def buttons(incident: dict) -> discord.ui.View | None:
    if not incident["saved"] or incident["released_by"]:
        return None
    label = {"pause": "Give the roles back", "ban": "Unban"}.get(incident["measure"], "End the timeout")
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=label, emoji="↩️", custom_id=f"{PREFIX}release:{incident['id']}"))
    view.stop()     # The cog answers it. Otherwise discord.py would listen as well.
    return view


def notice() -> discord.Embed:
    """What warns members in the trap channel."""
    return discord.Embed(
        title="⛔ Do not write in this channel", colour=RED,
        description="This is a trap for hacked accounts, which post their scams in every channel.\n\n"
                    "**Whoever writes here loses access to this server right away.** There is nothing to see here, so "
                    "you can mute or hide this channel.")
