"""What the bot posts."""

import re

import discord

from .rules import describe, many

ENTER, LEAVE = "giveaways:enter:", "giveaways:leave:"
DEFAULT_MESSAGE = "🎉 Congratulations {winners}! You won **{prize}**."
MAX_MESSAGE = 1000       # Leaves room for 20 mentions.


def button(giveaway_id: int, leave: bool = False) -> discord.ui.View:
    """The cog answers by the button's id, so discord.py must not listen as well."""
    view = discord.ui.View(timeout=None)
    if leave:
        view.add_item(discord.ui.Button(label="Leave the giveaway", custom_id=f"{LEAVE}{giveaway_id}"))
    else:
        view.add_item(discord.ui.Button(label="Enter", emoji="🎉", style=discord.ButtonStyle.primary,
                                        custom_id=f"{ENTER}{giveaway_id}"))
    view.stop()
    return view


def people(user_ids) -> str:
    return ", ".join(f"<@{user_id}>" for user_id in user_ids)


def card(giveaway: dict, entries: int, winners: list[int]) -> discord.Embed:
    spec, status = giveaway["spec"], giveaway["status"]
    lines = []
    if status == "ended":
        lines.append(f"🏆 Won by {people(winners)}" if winners else "🏆 Nobody won")
        lines.append(f"⌛ Ended <t:{giveaway['closed_at']}:f>")
    elif status == "cancelled":
        lines.append("🚫 This giveaway was cancelled")
    else:
        lines += [f"⏳ Ends <t:{giveaway['ends_at']}:R>, <t:{giveaway['ends_at']}:f>",
                  f"🏆 {many(spec['winners'], 'winner')}"]
    lines.append(f"👥 {many(entries, 'entry', 'entries')}")
    if giveaway["host_id"]:
        lines.append(f"🙋 Hosted by <@{giveaway['host_id']}>")
    parts = [spec["text"], "\n".join(lines)]
    if status in ("new", "open") and (needed := describe(spec)):
        parts.append("**Who can enter**\n" + "\n".join(f"• {line}" for line in needed))
    embed = discord.Embed(title=f"🎁 {spec['prize']}", description="\n\n".join(filter(None, parts)),
                          colour=int(spec["colour"][1:], 16))
    if spec["image"]:
        embed.set_image(url=spec["image"])
    return embed


def notify(spec: dict) -> dict:
    """Who is told about a new giveaway."""
    mention, allowed = spec["mention"], discord.AllowedMentions.none()
    if mention == "none":
        return {"allowed_mentions": allowed}
    if mention in ("everyone", "here"):
        allowed.everyone = True
        return {"content": f"@{mention}", "allowed_mentions": allowed}
    allowed.roles = [discord.Object(int(mention))]
    return {"content": f"<@&{mention}>", "allowed_mentions": allowed}


def result(giveaway: dict, winners: list[int], template: str, server: str, *, again: bool, entries: int) -> dict:
    """The message that tells who won. Only the winners are notified."""
    spec = giveaway["spec"]
    if not winners:
        why = "nobody who entered can win any more" if entries else "nobody entered"
        return {"content": f"The giveaway for **{spec['prize']}** is over. There is no winner, because {why}.",
                "allowed_mentions": discord.AllowedMentions.none()}
    template = template.strip()[:MAX_MESSAGE] or DEFAULT_MESSAGE
    if "{winners}" not in template:
        template = "{winners} " + template
    values = {"winners": people(winners), "prize": spec["prize"], "server": server,
              "host": f"<@{giveaway['host_id']}>" if giveaway["host_id"] else server}
    # In one go, so that a prize called "{host}" stays what it is.
    text = re.sub(r"\{(winners|prize|host|server)\}", lambda found: values[found[1]], template)
    return {"content": (f"🔁 **New draw:** {text}" if again else text)[:2000],
            "allowed_mentions": discord.AllowedMentions(everyone=False, roles=False,
                                                        users=[discord.Object(user) for user in winners])}
