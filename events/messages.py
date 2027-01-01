"""What the bot posts."""

import discord

from .when import HOUR, REPEATS, lasting

ENTER, LEAVE = "events:enter:", "events:leave:"
SHOWN = {"going": 30, "waiting": 15}      # How many names fit into a card.
NO_MENTIONS = discord.AllowedMentions.none()


def phase(event: dict, now: float) -> str:
    """ended, cancelled, started, closed (sign-ups only) or open."""
    if event["status"] in ("ended", "cancelled"):
        return event["status"]
    if now >= event["starts_at"]:
        return "started"
    return "closed" if now >= closes_at(event) else "open"


def closes_at(event: dict) -> int:
    return event["starts_at"] - event["spec"]["closes"] * 60


def ends_at(event: dict) -> int:
    return event["starts_at"] + event["spec"]["length"] * 60


def full(spec: dict, going: int) -> bool:
    return bool(spec["places"]) and going >= spec["places"]


def buttons(event: dict, state: str, going: int) -> discord.ui.View | None:
    """The cog answers by the button's id, so discord.py must not listen as well."""
    if state not in ("open", "closed"):
        return None
    view, spec = discord.ui.View(timeout=None), event["spec"]
    if state == "open":
        taken = full(spec, going)
        view.add_item(discord.ui.Button(
            label="Sign up" if not taken else "Join the waiting list" if spec["waitlist"] else "Full",
            style=discord.ButtonStyle.secondary if taken else discord.ButtonStyle.success,
            disabled=taken and not spec["waitlist"], custom_id=f"{ENTER}{event['id']}"))
    view.add_item(discord.ui.Button(label="Leave", custom_id=f"{LEAVE}{event['id']}"))
    view.stop()
    return view


def people(user_ids) -> str:
    return " ".join(f"<@{user_id}>" for user_id in user_ids)


def _names(user_ids: list[int], most: int) -> str:
    left = len(user_ids) - most
    return people(user_ids[:most]) + (f" and {left:,} more" if left > 0 else "")


def where(spec: dict) -> str:
    return " · ".join(filter(None, (f"<#{spec['voice_id']}>" if spec["voice_id"] else "", spec["place"])))


def card(event: dict, state: str, signups: dict[str, list[int]]) -> discord.Embed:
    spec, starts_at, going = event["spec"], event["starts_at"], signups["going"]
    lines = [f"🕒 <t:{starts_at}:F>" + (f", <t:{starts_at}:R>" if state in ("open", "closed") else "")]
    lines[0] = {"cancelled": f"🚫 Cancelled. It was planned for <t:{starts_at}:F>",
                "ended": f"⌛ This event is over. It started <t:{starts_at}:F>",
                "started": f"▶️ Started <t:{starts_at}:R>"}.get(state, lines[0])
    if state != "cancelled":
        lines.append(f"⏳ Lasts {lasting(spec['length'])}")
    if place := where(spec):
        lines.append(f"📍 {place}")
    if state in ("open", "closed", "started") and spec["repeat"]:
        lines.append(f"🔁 {REPEATS[spec['repeat']]}")
    if event["host_id"]:
        lines.append(f"🙋 Hosted by <@{event['host_id']}>")
    if state == "open":
        if spec["roles"]:
            lines.append(f"🔒 For {' or '.join(f'<@&{role}>' for role in spec['roles'])}")
        if spec["closes"]:
            lines.append(f"✍️ Sign up by <t:{closes_at(event)}:f>")
    elif state == "closed":
        lines.append("✍️ Sign-ups are closed")
    embed = discord.Embed(title=f"📅 {spec['title']}", colour=int(spec["colour"][1:], 16),
                          description="\n\n".join(filter(None, (spec["text"], "\n".join(lines)))))
    places = f" of {spec['places']:,}" if spec["places"] else ""
    embed.add_field(name=f"✅ Going ({len(going):,}{places})", value=_names(going, SHOWN["going"]) or "Nobody yet")
    if signups["waiting"] and state in ("open", "closed"):
        embed.add_field(name=f"🪑 Waiting list ({len(signups['waiting']):,})",
                        value=_names(signups["waiting"], SHOWN["waiting"]))
    if spec["image"]:
        embed.set_image(url=spec["image"])
    return embed


def notify(mention: str) -> dict:
    """Who is told about a new event."""
    allowed = discord.AllowedMentions.none()
    if mention == "none":
        return {"allowed_mentions": allowed}
    if mention in ("everyone", "here"):
        allowed.everyone = True
        return {"content": f"@{mention}", "allowed_mentions": allowed}
    allowed.roles = [discord.Object(int(mention))]
    return {"content": f"<@&{mention}>", "allowed_mentions": allowed}


def notice(event: dict, kind: str, now: float) -> str:
    """What members are told about an event they signed up for."""
    spec, starts_at = event["spec"], event["starts_at"]
    title, place = f"**{spec['title']}**", f"\n📍 {where(spec)}" if where(spec) else ""
    if kind == "remind":
        if now >= starts_at:
            return f"▶️ {title} starts now!{place}"
        soon = f"<t:{starts_at}:R>" if starts_at - now < 12 * HOUR else f"<t:{starts_at}:R>, <t:{starts_at}:F>"
        return f"⏰ {title} starts {soon}.{place}"
    if kind == "up":
        return (f"🎉 A place became free, so you are now signed up for {title}. It starts <t:{starts_at}:F>."
                f"{place}\nIf you cannot come, press **Leave** below the event.")
    if kind == "moved":
        return f"🕒 {title} has a new time: <t:{starts_at}:F>.{place}"
    return f"🚫 {title}, planned for <t:{starts_at}:F>, was cancelled."
