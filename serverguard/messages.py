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


def raid_alert(raid: dict) -> discord.Embed:
    """`raid` with the number of members by what became of them."""
    counts, on = raid["counts"], raid["state"] == "on"
    title, colour = {
        "on": ("🚧 Raid mode is on", RED), "noticed": ("🚧 Many members are joining", RED),
        "over": ("🚧 The raid is over" if raid["started_by"] else "🚧 The rush is over", GREEN),
    }[raid["state"]]
    total = sum(counts.values())
    text = f"{total} {'member' if total == 1 else 'members'} joined"
    text += " at once." if raid["cause"] == "rush" else " in the last minutes."
    if raid["started_by"]:
        text += f" Turned on by {plain(raid['started_by'])}."
    embed = discord.Embed(title=title, description=text, colour=colour)
    if on:
        done, saved = [], raid["saved"]
        if "invites" in saved or saved.get("paused"):
            done.append("Invites are paused.")
        if saved.get("channels"):
            done.append(f"Slow mode of {saved['slow']} seconds in {len(saved['channels'])} channels.")
        embed.add_field(name="Now", value="\n".join([*done, f"Ends <t:{raid['until_at']}:R>."]), inline=False)
    gone = [f"{counts[key]} {name}" for key, name in (
        ("banned", "banned"), ("kicked", "kicked"), ("unbanned", "unbanned again"), ("left", "left by themselves"),
        ("here", "still here")) if counts.get(key)]
    if gone:
        embed.add_field(name="Who joined", value=", ".join(gone), inline=False)
    if raid["state"] == "over" and raid["ended_by"]:
        embed.add_field(name="Ended by", value=plain(raid["ended_by"]), inline=False)
    if raid["problem"]:
        embed.add_field(name="⚠️ Needs your attention", value=plain(raid["problem"], 900), inline=False)
    return embed.set_footer(text=f"Raid #{raid['id']}")


def _view(*entries) -> discord.ui.View | None:
    view = discord.ui.View(timeout=None)
    for label, emoji, style, custom_id in entries:
        view.add_item(discord.ui.Button(label=label, emoji=emoji, style=style, custom_id=f"{PREFIX}{custom_id}"))
    view.stop()     # The cog answers it. Otherwise discord.py would listen as well.
    return view if entries else None


def raid_buttons(raid: dict) -> discord.ui.View | None:
    grey, blue = discord.ButtonStyle.secondary, discord.ButtonStyle.primary
    entries = []
    if raid["state"] == "on":
        entries.append(("End raid mode", "✅", grey, f"raid-off:{raid['id']}"))
    elif raid["state"] == "noticed":
        entries.append(("Turn raid mode on", "🚧", blue, f"raid-on:{raid['id']}"))
    if raid["counts"].get("here"):
        entries.append(("Remove who joined", "🧹", grey, f"raid-ask:{raid['id']}"))
    return _view(*entries)


def removal_buttons(number: int, last: int) -> discord.ui.View:
    red = discord.ButtonStyle.danger
    return _view(("Ban them", "🔨", red, f"raid-ban:{number}:{last}"),
                 ("Kick them", "👢", discord.ButtonStyle.secondary, f"raid-kick:{number}:{last}"))


def notice() -> discord.Embed:
    """What warns members in the trap channel."""
    return discord.Embed(
        title="⛔ Do not write in this channel", colour=RED,
        description="This is a trap for hacked accounts, which post their scams in every channel.\n\n"
                    "**Whoever writes here loses access to this server right away.** There is nothing to see here, so "
                    "you can mute or hide this channel.")
